"""A deterministic adapter for known, synthetic samples only. No network or inference."""
import base64
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path

from backend.equipment.equipment_media import AnalysisError

ASSETS = Path(__file__).resolve().parents[2] / "demo" / "assets"
EDGE = [378, 425, 637, 663]
OPENING = [385, 466, 889, 785]


@lru_cache
def catalog():
    return {sha256((ASSETS / filename).read_bytes()).digest(): filename
            for filename in ("edge-before.png", "edge-after.png", "opening.png", "opening-after.png")}


def sample(url):
    if not url.startswith("data:image/"):
        return None
    raw = base64.b64decode(url.split(",", 1)[1], validate=True)
    return catalog().get(sha256(raw).digest())


def respond(urls, prompt, response_type):
    from backend.api.ai import Findings, RAG_SELECTOR_PROMPT
    from backend.knowledge.knowledge import Choices
    from backend.inspection.rectification_verification import ModelVerdict

    if response_type is Findings:
        name = sample(urls[0])
        if name is None:
            return Findings(site_type="不确定", scene="演示范围以外的画面", visibility="unjudgeable",
                            hazards=[], review_notes=["本地演示仅识别随附样例。"])
        hazards = []
        if name == "edge-before.png":
            hazards.append(dict(
                hazard_code="EDG001", title="楼层临边防护中断", severity="高", confidence=.96,
                location="画面中央，两根黄色立柱之间", bbox=EDGE,
                evidence="楼层临边两段黄色护栏之间存在缺口，横杆和踢脚板均不连续。",
                consequence="人员靠近临边时可能坠落。",
                recommendation="先隔离缺口，通知项目负责人安排现场复查。",
                rectification="核实缺口位置，补齐防护并提交同角度照片，由负责人验收。"))
        elif name == "opening.png":
            hazards.append(dict(
                hazard_code="EDG002", title="楼板预留洞口未见盖板", severity="高", confidence=.93,
                location="画面中部的混凝土楼面", bbox=OPENING,
                evidence="楼面洞口敞开，未见覆盖或围护。",
                consequence="人员经过时可能踩空。",
                recommendation="临时隔离并请现场负责人核实防护。",
                rectification="核对防护方案，补齐防护并验收。"))
        return Findings(site_type="房建施工", scene="合成工地样例", visibility="clear",
                        hazards=hazards, review_notes=["演示模式使用预设结果，不能作为现场判断。"])
    if response_type is Choices and prompt.startswith(RAG_SELECTOR_PROMPT):
        rows = json.loads(prompt[len(RAG_SELECTOR_PROMPT):])
        return Choices(selections=[dict(hazard_index=row["hazard_index"],
                       citations=[dict(chunk_id=c["chunk_id"], article=c["article"])
                                  for c in row["candidates"][:1]]) for row in rows])
    if response_type is ModelVerdict:
        pictures = [sample(url) for url in urls]
        if pictures[:2] == ["opening.png", "opening-after.png"]:
            return ModelVerdict(result="pass", reason="演示对照图中原洞口已覆盖，请人工确认锚固情况。",
                                confidence=.94, same_location=True, target_visible=True,
                                evidence=[dict(before_box=OPENING, after_box=OPENING,
                                               finding="对应位置新增带斜纹标记的盖板。")])
        if pictures[:2] == ["edge-before.png", "edge-after.png"]:
            return ModelVerdict(result="pass", reason="演示对照图中原缺口已由黄色护栏覆盖，请人工确认连接。",
                                confidence=.96, same_location=True, target_visible=True,
                                evidence=[dict(before_box=EDGE, after_box=EDGE,
                                               finding="缺口处新增横杆、网片和踢脚板。")])
        return ModelVerdict(result="uncertain", reason="非配套演示图，请转人工核对。", confidence=.0,
                            same_location=False, target_visible=False, evidence=[])
    raise AnalysisError(503, "本地演示不连接外部模型。")
