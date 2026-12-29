"""Compile grounded prose only after the final production units have been assembled."""
import hashlib
import json
import re
from uuid import uuid4

from app.core.contracts.directing.storyboard_prompt import GeneratedVideoPrompt, StoryboardPromptOutput, StoryboardPromptPlacements
from app.schemas.generation_canvas import CanvasDocument, PromptDocument, VideoModelCard
from app.services.directing.errors import DirectingOutputError
from app.services.directing.storyboard_review import invoke_storyboard_json


def prompt_units(checkpoint):
    """Public review evidence includes the exact editable text and attachment plan."""
    document = CanvasDocument.model_validate(checkpoint['document'])
    origins = document.storyboard.origins if document.storyboard else {}
    return [{'card_id': card.id, 'prompt': card.prompt.model_dump(mode='json'),
             'adopted_design_keys': [origins[row.card_id].semantic_key for row in card.generated_prompt.designs
                                    if row.card_id in origins],
             'generated_prompt': card.generated_prompt.model_dump(mode='json'),
             'inputs': writing_inputs(document, card, {'script_text': '', 'mode': document.storyboard.mode if document.storyboard else 'complete'})}
            for card in document.cards if isinstance(card, VideoModelCard) and card.generated_prompt]



def writing_inputs(document, card, args):
    """Offer actual adopted identities, including references awaiting their media output."""
    cards = {row.id: row for row in document.cards}
    designs, references = [], []
    for binding in card.input_bindings:
        source = cards.get(binding.source.card_id)
        if source is None:
            continue
        row = {'binding_id': binding.id, 'card': source.model_dump(mode='json'),
               'input_port': binding.input_port, 'subject_name': binding.subject_name}
        (designs if source.type.startswith('direction.') else references).append(row)
    unit = next((shot.model_dump(mode='json') for shot in document.storyboard.shots if card.id in shot.model_card_ids), None) if document.storyboard else None
    segment = next((item for item in (unit or {}).get('segments', []) if item['model_card_id'] == card.id), None)
    continuity = {}
    if segment and unit:
        ordered = unit['model_card_ids']
        index = ordered.index(card.id)
        continuity = {'segment_number': index + 1, 'segment_count': len(ordered)}
        if index and isinstance(previous := cards.get(ordered[index - 1]), VideoModelCard):
            continuity['previous_segment_text'] = '\n'.join(part.text for part in previous.prompt.segments if part.kind == 'text')
        unit['segments'] = [segment]
        unit['model_card_ids'] = [card.id]
        if 'reference_uses' in unit:
            unit['reference_uses'] = [use for use in unit['reference_uses'] if use['model_card_id'] == card.id]
    excerpt = next((origin.excerpt for origin in document.storyboard.origins[card.id].sources), '') if (
        unit and card.id in document.storyboard.origins) else ''
    return {'prompt_unit': {'card_id': card.id, 'shot': unit, 'segment': segment, **continuity, **({'excerpt': excerpt} if excerpt else {})},
            'script_text': excerpt or args['script_text'],
            **({'shooting_notes': args['shooting_notes']} if args.get('shooting_notes') else {}),
            'designs': designs, 'references': references, 'config': card.config.model_dump(mode='json'), 'mode': args['mode'],
            'correction_notes': args.get('structure_resume', {}).get('correction_notes', args.get('correction_notes', ''))}


def _writer_inputs(inputs):
    offered = dict(inputs)
    if shot := inputs.get('prompt_unit', {}).get('shot'):
        # Reference planning also contains unavailable assets and bindings belonging to other units.
        offered['prompt_unit'] = {**inputs['prompt_unit'], 'shot': {
            key: value for key, value in shot.items() if key not in ('reference_uses', 'reference_overrides')}}
    return offered


def input_identity(inputs, generated=None):
    """Only changes to incorporated content invalidate fixed prose, not attachment edits."""
    inputs = json.loads(json.dumps(_writer_inputs(inputs)))
    attached = {row['card_id'] for row in (generated or {}).get('designs', []) if row['placement'] in ('before', 'after')}
    for row in [*inputs['designs'], *inputs['references']]:
        row['card'].pop('sources', None)
        if row['card']['id'] in attached:
            row['card'] = {'id': row['card']['id'], 'type': row['card']['type']}
    return hashlib.sha256(json.dumps(inputs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def write_video_prompt(llm, inputs, guidance=''):
    """Write the unit once and validate placement of every adopted design."""
    # Locally scoped labels keep the writer from having to transcribe UUIDs.
    offered = _writer_inputs(inputs)
    binding_ids, card_ids = {}, {}
    for group in ('designs', 'references'):
        offered[group] = []
        for row in inputs.get(group, []):
            binding = binding_ids.setdefault(row['binding_id'], f'input-{len(binding_ids) + 1}')
            card = card_ids.setdefault(row['card']['id'], f'card-{len(card_ids) + 1}')
            offered[group].append({**row, 'binding_id': binding, 'card': {**row['card'], 'id': card}})
    if 'current_prompt' in inputs:
        offered['current_prompt'] = [
            {'kind': 'text', 'text': part['text']} if part['kind'] == 'text'
            else {'kind': 'reference', 'binding_id': binding_ids[part['binding_id']]}
            for part in inputs['current_prompt']
            if part['kind'] == 'text' or part.get('binding_id') in binding_ids]
    result = invoke_storyboard_json(llm, offered, StoryboardPromptOutput,
        f'{guidance}\n'
        '编写此视频单元的设计性提示词，原文仅为事实依据，结合设计编写可执行的动作、表演、对白与镜头描述，不能照抄原文或仅排列引用。'
        'mode 为 faithful 时不新增原文之外的事实或动作，只组织已提供设计。仅编写 prompt_unit 所属单元，不将其他镜头动作带入。reference 片段只能选用本次 designs 或 references 行首的 input-N；references 为空时人物和道具只写名称。人物素材引用以 reference 片段插入句中，不自行编造素材或名称映射。'
        'shooting_notes 为全场创作者拍摄说明，仅采用属于本段的要求。写清本段的起始姿态、机位、取景范围和结束姿态。'
        '每个视频单元只写一个机位与一个连续动作节拍，镜头运动须在同一连续镜头内完成；不得在一条提示词中安排镜头切换或多阶段运镜（如“随后镜头…落幅…继续下摇…结尾镜头…”），同一单元的对白只写给一个说话人，不得安排多人轮流出镜对话。'
        '提示词必须精炼直白、直接写重点，总长度严格控制在 80～150 字以内，禁止写冗长绕口的小作文：只写【画幅景别与人物位置】+【1～2 个清晰可见的核心动作或表情变化】+【如有台词则写单人单句台词】。'
        '严禁写入视频模型听不懂的剪辑/制作元话术与废话（如“作为末帧递向下一镜”“由下一镜承接”“整镜3秒，节奏为开头约1秒、随后约1秒、结尾约1秒”“本镜无台词，不对任何角色安排对白”“口型成句却不出声”“严格保持其中的五官发型服装一致”等套话），不要按秒切分琐碎微表情。'
        '若本镜头没有画面内人物开口说台词，严禁写入“画外音、画外怒吼、画外喊声、怒吼声炸响、尾音散去、环境声、全程无对白”等任何听觉或对白字样，一律改写为纯视觉神态与肢体反应（例如写“突然受惊猛地睁眼僵住”），避免视频模型误判成画面内人物张嘴喊叫。'
        '除角色实际说出口的完整台词外，描述语气、停顿或表演指导时严禁再次用双引号引用台词中的词语或片段（例如不得写“到句尾“丢人现眼”收尾”），避免配音系统把指导里的引号误判为第二句台词重复朗读。'
        '每个运镜阶段统一取景表述，保留指定的景别变化和焦距。按该阶段画幅写可见动作；未指定景别时直接写画面边界和主体相对位置，省略未指定的术语和参数。'
        '动作发生不等于局部细节必须入画。用画内可见的变化表现动作，省略原文和设计未要求的局部特写。'
        '原文已明确的动作必须保留实际动作及其结果。画幅看不到脚时，仍写明走动或迈步，用画内的身体位置变化表现，不能用倾身代替位移。'
        '跨镜接触或持物状态以原文和既有设计为准。没有依据指定左右手时沿用“一只手”或“同一只手”，不自行指定。'
        '同镜分段按 segment_number / segment_count 定位。继承 previous_segment_text 的收尾姿态、机位与取景，'
        '按本段 excerpt 安排动作与声音的时点，结合本单元采用的声音设计；已结束的事件不可再演。'
        'designs 必须逐一列出输入 designs 的 card.id，不重不漏。body 表示已融合到文字，不再追加；reference 表示正文引用整卡且不重复转述；before/after 表示独立附加。'
        '动作、节拍、事件、表演、站位、活动、对白、运镜默认融入正文；整体风格、摄影机、灯光、情境、锚点、叙事、环境默认前置；规则、事实、创作控制、指导、验收默认后置。'
        '具体阶段、动作、目标画面优先于类型，焦点、构图、连续性、声音按实际作用判断；制作片段指导融入正文。保留未定和适用范围。'
        '原文或拍摄说明未限定全部声音时，不自行写“只有这些声音”。保留明确的禁声与静默要求。'
        '局部修正以 current_prompt 的原文和内联引用为底稿，只修改 review_findings 指出的矛盾，保留其余动作、时序和声画要求。'
        '调整取景时，保留原文的动作种类、数量和发生顺序；画幅里的可见线索不能取代实际动作。'
        '若取景名称与明确的可见范围矛盾，先保留创作者和已采用设计的约束，统一相关表述，避免再叠加一个景别名称。'
        '参考 creator_opinion，排除 rejected_approaches。segments 仅含可拍摄的提示词与引用，省略面向用户的来源说明和取舍说明。'
        '只返回 JSON。', '视频提示词生成结果无效，请重试提示词生成', response_label='提示词响应')
    assert isinstance(result, StoryboardPromptOutput)
    bindings = {row['binding_id']: row for row in [*offered['designs'], *offered['references']]}
    card_to_binding = {row['card']['id']: row['binding_id'] for row in [*offered['designs'], *offered['references']]}
    expected = {row['card']['id'] for row in offered['designs']}
    # Sanitize harmless LLM formatting quirks (extra non-design card IDs, duplicates, card-N vs input-N refs).
    seen_designs = set()
    cleaned_designs = []
    for row in result.designs:
        if row.card_id in expected and row.card_id not in seen_designs:
            seen_designs.add(row.card_id)
            cleaned_designs.append(row)
    result.designs = cleaned_designs
    cleaned_segments = []
    for part in result.segments:
        if part.kind == 'text':
            if re.search(r'(?<!\\)@', part.text):
                part = part.model_copy(update={'text': re.sub(r'(?<!\\)@', '', part.text)})
            cleaned_segments.append(part)
        elif part.kind == 'reference':
            ref_id = part.binding_id
            if ref_id not in bindings and ref_id in card_to_binding:
                ref_id = card_to_binding[ref_id]
                part = part.model_copy(update={'binding_id': ref_id})
            if ref_id in bindings:
                cleaned_segments.append(part)
    result.segments = cleaned_segments
    placements = {row.card_id: row.placement for row in result.designs}
    references = {part.binding_id for part in result.segments if part.kind == 'reference'}
    if not any(part.kind == 'text' and part.text.strip() for part in result.segments):
        raise DirectingOutputError('视频提示词正文为空，请重试提示词生成')
    if missing := expected - placements.keys():
        correction = invoke_storyboard_json(llm, {
            'segments': [part.model_dump() for part in result.segments],
            'missing_designs': [row for row in offered['designs'] if row['card']['id'] in missing],
        }, StoryboardPromptPlacements,
            '这份提示词正文已生成。只补齐 missing_designs 的采用方式，每个 card.id 恰好一次。'
            '已融入正文选 body，已有绑定引用选 reference，其余按实际设计选择 before 或 after。不得重写正文。',
            '提示词缺少的设计采用方式未能补齐')
        assert isinstance(correction, StoryboardPromptPlacements)
        additions = {row.card_id: row.placement for row in correction.designs if row.card_id in missing}
        for row in correction.designs:
            if row.card_id in missing and row.card_id not in placements:
                result.designs.append(row)
                placements[row.card_id] = row.placement
        for card_id in missing - placements.keys():
            from app.core.contracts.directing.storyboard_prompt import StoryboardPromptDesign
            result.designs.append(StoryboardPromptDesign(card_id=card_id, placement='body'))
            placements[card_id] = 'body'
    referenced_cards = {bindings[binding_id]['card']['id'] for binding_id in references}
    for row in result.designs:
        if row.card_id in referenced_cards and row.placement != 'reference':
            row.placement = 'reference'
            placements[row.card_id] = 'reference'
        elif row.placement == 'reference' and row.card_id not in referenced_cards:
            row.placement = 'body'
            placements[row.card_id] = 'body'
    original_bindings = {label: key for key, label in binding_ids.items()}
    original_cards = {label: key for key, label in card_ids.items()}
    for part in result.segments:
        if part.kind == 'reference':
            part.binding_id = original_bindings[part.binding_id]
    for design in result.designs:
        design.card_id = original_cards[design.card_id]
    return result


def apply_video_prompt(card, result):
    """Persist real binding references; display names never become identity keys."""
    card.prompt = PromptDocument.model_validate({'segments': [
        {'id': uuid4().hex, 'kind': part.kind, **({'text': part.text} if part.kind == 'text' else {'binding_id': part.binding_id})}
        for part in result.segments]})
    card.generated_prompt = GeneratedVideoPrompt(designs=result.designs)


def _sanitize_static_frame_text(raw_text: str) -> str:
    """Deterministically strip dialogue, audio, camera-movement jargon, and later-beat motion."""
    text = (raw_text or '').strip()
    if not text:
        return ''
    # Strip leading video-reference boilerplate ("以为首帧参考，严格保持...一致。")
    text = re.sub(r'^以[^，。；]{0,20}为首帧参考[，。；：\s]*', '', text)
    text = re.sub(r'^严格保持[^。；]{0,60}一致[，。；：\s]*', '', text)
    # Cut off audio/sound tails and later-beat motion ("随后：" / "接着：" / "结尾：")
    text = re.sub(r'[。；\s]*(?:声音|音效|配音|对白声音)[：:].*$', '', text).strip()
    opening = re.split(r'[。；\s]*(?:随后|接着|然后|紧接着|随后他|随后她|结尾)[：:，,]?', text, maxsplit=1)[0].strip()
    if len(opening) >= 20:
        text = opening
    # Remove any quoted dialogue (“...” or "...")
    text = re.sub(r'[“"][^”"]*[”"]', '', text)
    # Remove video-only camera continuity/movement terms while preserving framing/composition clauses
    text = re.sub(r'(?:，\s*)?(?:固定机位长镜头|连续长镜头|长镜头|全程不推不摇不切|全程不推不摇|不推不摇不切|不推不摇|不切换|缓缓推近|缓慢推近|推近幅度[^，。；]*|推拉摇移|摇镜|跟拍|全程不越轴)[：:，、\s]*', '', text)
    # Remove dialogue/speech delivery clauses
    text = re.sub(r'[^，。；]*?(?:开口|冷声|台词|吐字|语气|语速|说[道着]?|低声|追问|质问|反问|喝道|怒喝|怒吼|大吼|厉声)[^，。；]*[，。；]?', '', text)
    text = re.sub(r'^(?:开头|起手|画面开始)[：:\s]*', '', text)
    text = re.sub(r'[：:]\s*[：:]', '：', text)
    text = re.sub(r'[，,]{2,}', '，', text)
    text = re.sub(r'[。]{2,}', '。', text)
    text = re.sub(r'^[，。；、：\s]+', '', text).strip()
    if len(text) > 220:
        text = text[:220].rsplit('。', 1)[0] + '。'
    return text.strip()


def write_keyframe_image_prompt(llm, video_text: str, ref_names: list[str]) -> str:
    """Use LLM to distill a pure t=0 static still-frame visual prompt with zero dialogue or motion."""
    from pydantic import BaseModel, ConfigDict, Field

    class KeyframeStillPrompt(BaseModel):
        model_config = ConfigDict(extra='forbid')
        still_prompt: str = Field(min_length=10, max_length=400)

    try:
        result = invoke_storyboard_json(
            llm,
            {'video_prompt': video_text, 'reference_objects': ref_names},
            KeyframeStillPrompt,
            '你是专业影视剧照摄影师。请根据 video_prompt，改写为本镜头第 0 秒定格瞬间的【纯静态首帧画面提示词】（80~140字），'
            '只输出 JSON：{"still_prompt": "..."}。\n'
            '严格遵守：\n'
            '1. 只描述第 0 秒静止定格瞬间：场景环境与光线、画幅景别、每个人物在画面中的左右位置、站姿/坐姿、表情、眼神方向、手中拿着的道具。\n'
            '2. 严禁出现任何台词、引号、说话/开口/语气/吐字/声音/音效描写。\n'
            '3. 严禁出现时间推进词（开头、随后、接着、然后、结尾）和视频运镜术语（长镜头、推拉摇移、不推不摇不切、滑行过程）。\n'
            '4. 严禁出现字幕、文字气泡、水印。\n'
            '5. 直接描写画面内容即可，不要写“图1/图2”编号（系统会自动前置编号）。',
            '首帧静态提示词生成失败',
            response_label='首帧提示词响应',
        )
        assert isinstance(result, KeyframeStillPrompt)
        cleaned = _sanitize_static_frame_text(result.still_prompt)
        if len(cleaned) >= 16:
            return cleaned
    except Exception:
        pass
    return _sanitize_static_frame_text(video_text)


def sync_keyframe_image_prompt(document: CanvasDocument, video_card: VideoModelCard, *, llm=None) -> None:
    """Populate the upstream bridged keyframe ImageModelCard prompt with a strict t=0 static still-frame description."""
    from app.schemas.generation_canvas import ImageModelCard
    cards = {card.id: card for card in document.cards}
    first_frame_binding = next((b for b in video_card.input_bindings if b.input_port == 'first_frame'), None)
    if not first_frame_binding:
        return
    keyframe_card = cards.get(first_frame_binding.source.card_id)
    if not isinstance(keyframe_card, ImageModelCard):
        return
    raw_text = ''.join(part.text for part in video_card.prompt.segments if part.kind == 'text').strip()
    if not raw_text:
        return
    image_bindings = [b for b in keyframe_card.input_bindings if b.input_port == 'image']
    ref_names = [getattr(cards.get(b.source.card_id), 'name', '') or f'参考{idx}' for idx, b in enumerate(image_bindings, 1)]
    visual_text = write_keyframe_image_prompt(llm, raw_text, ref_names) if llm is not None else _sanitize_static_frame_text(raw_text)
    if not visual_text:
        visual_text = _sanitize_static_frame_text(raw_text) or raw_text[:160]
    segments: list[dict] = []
    if image_bindings:
        segments.append({'id': uuid4().hex, 'kind': 'text', 'text': '请综合融合参考图（'})
        for idx, binding in enumerate(image_bindings, 1):
            if idx > 1:
                segments.append({'id': uuid4().hex, 'kind': 'text', 'text': '，'})
            segments.append({'id': uuid4().hex, 'kind': 'text', 'text': f'图{idx}是'})
            segments.append({'id': uuid4().hex, 'kind': 'reference', 'binding_id': binding.id})
        segments.append({'id': uuid4().hex, 'kind': 'text',
                         'text': f'），将人物自然融入参考场景中，保持五官、发型、服装与环境一致。首帧静态电影剧照（无字幕无文字）：{visual_text}'})
    else:
        segments.append({'id': uuid4().hex, 'kind': 'text',
                         'text': f'首帧静态电影剧照（无字幕无文字）：{visual_text}'})
    keyframe_card.prompt = PromptDocument.model_validate({'segments': segments})
