"""Reviewers submit original reports. Validation never approves the creative work."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tests import test_contract_review as fixtures


@pytest.fixture
def example():
    case = fixtures.ContractToolingTest()
    case.setUp()
    try:
        detail = case._create(body="## f01 Example\nsource: #1\ncharacters: c1\n\n~~~positive\nchar_a, solo\n~~~\n")
        case.cid = detail["id"]
        case.frame = detail["frames"][0]
        yield case
    finally:
        case.tearDown()


def draft(case, pack, key, *, image=False):
    meta = f"{case.cid} {key['review_id']}"
    review = "- f01 | 角色和正词的朝向记录相符，背景和交界未发现冲突。"
    defects = "无"
    if image:
        meta += f" {key['blind_sha256']} {key['blind_locked_path']}"
        defects = "D1 | f01#1 | 阻断 | 画面右侧轮廓消失，证据明确。"
        review = ("- f01#1 | 视觉硬伤-阻断 | 右侧轮廓缺失，和盲看阶段描述相同。\n"
                  "- f01#2 | 结构成立 | 原图边缘物体轮廓连续，方向保持一致。")
    return (f"## 1 元数据\n{meta}\n## 2 缺陷总表\n{defects}\n## 3 逐项核验\n{review}\n"
            "## 4 核验轨迹与剩余疑点\n- f01 对照右侧边缘，核实树干与边缘之间的留白。\n"
            "- f01 检查场景前后光源位置，阴影和环境保持一致。\n")


def test_submit_review_with_only_an_underscore_extension(example, tmp_path):
    example.service.import_frames(example.cid, "## f48_1 Test\nsource: #1\n\n~~~positive\nchar_a, solo\n~~~\n")
    code, pack = example._cli("contract", "pack-review", example.cid, "--section", "f48")
    assert code == 0 and pack["target_frames"] == ["f48_1"]
    src = tmp_path / "review.md"
    src.write_text(draft(example, pack, pack).replace("- f01 ", "- f48_1 "), encoding="utf-8")
    assert example._cli("contract", "submit-review", pack["pack_path"], "--report-file", str(src))[0] == 0


def test_original_is_preserved_and_cannot_be_replaced(example, tmp_path):
    code, p = example._cli("contract", "pack-review", example.cid, "--frames", "f01")
    assert code == 0
    original = draft(example, p, p).replace("\n", "\r\n").encode()
    src = tmp_path / "review.md"
    src.write_bytes(original)
    pack = p["pack_path"]
    args = ("contract", "submit-review", pack, "--report-file", str(src))
    code, result = example._cli(*args)
    assert code == 0 and not result["reused"]
    report = Path(p["suggested_report_path"])
    assert report.read_bytes() == original == Path(result["original_path"]).read_bytes()
    assert example._cli(*args)[1]["reused"]
    assert example._cli("contract", "pack-review", example.cid, "--frames", "f01")[1]["review_status"] == "verified"
    assert example._cli("contract", "validate-review", pack)[1]["report_sha256"] == result["report_sha256"]
    src.write_bytes(original + b"\n")
    assert example._cli(*args)[0] == 2
    assert report.read_bytes() == original
    report.write_text("short summary", encoding="utf-8")
    assert example._cli("contract", "validate-review", pack)[0] == 2
    assert Path(result["original_path"]).read_bytes() == original
    assert example._cli("contract", "pack-review", example.cid, "--frames", "f01")[1]["review_status"] == "needs_check"


def test_incomplete_or_different_pack_is_rejected(example, tmp_path):
    _, p = example._cli("contract", "pack-review", example.cid, "--frames", "f01")
    text = draft(example, p, p)
    src = tmp_path / "raw.md"
    for bad in (text.split("## 4")[0], text.replace("f01", "f010"),
                text.replace(p["review_id"], "other"), text.rsplit("- f01", 1)[0],
                text.replace("## 2 缺陷总表\n无", "## 2 缺陷总表\n")):
        src.write_text(bad, encoding="utf-8")
        assert example._cli("contract", "submit-review", p["pack_path"], "--report-file", str(src))[0] == 2
        assert not Path(p["suggested_report_path"]).exists()
    src.write_text(text, encoding="utf-8")
    assert example._cli("contract", "validate-review", p["pack_path"], "--report-file", str(src))[0] == 0
    assert not Path(p["suggested_report_path"]).exists()


def test_blind_snapshot_coverage_and_severity(example, tmp_path):
    for name in ("a.png", "b.png"):
        example._image("contract_20260101_0001", example.frame, example.cid, name)
    _, pack = example._cli("contract", "pack-review", example.cid, "--kind", "image")
    file = tmp_path / "raw.md"
    file.write_text("too early", encoding="utf-8")
    args = ("contract", "submit-review", pack["pack_path"], "--report-file", str(file))
    assert example._cli(*args)[0] == 2
    blind = ("### f01#1\n" + "复查右侧树干有明显的内部截断。" * 5 + "盲看初判：视觉硬伤-阻断\n"
             "### f01#2\n" + "复查画面轮廓和边界没有发现异常。" * 5 + "盲看初判：结构成立\n")
    code, unlocked = example._cli("contract", "unlock-review", pack["pack_path"], "--blind-text", blind)
    assert code == 0
    text = draft(example, pack, unlocked, image=True)
    for bad in [text.replace("f01#2", "f01#20"), text.replace("视觉硬伤-阻断", "结构成立"),
                text.replace(unlocked["blind_sha256"], "bad"), text.replace("D1 | f01#1 | 阻断", "无")]:
        file.write_text(bad, encoding="utf-8")
        assert example._cli(*args)[0] == 2
    file.write_text(text, encoding="utf-8")
    assert example._cli(*args)[0] == 0
    Path(unlocked["blind_locked_path"]).write_text("changed", encoding="utf-8")
    assert example._cli("contract", "validate-review", pack["pack_path"])[0] == 2


def test_concurrent_submission_has_one_publisher(example):
    from tags_machine_core.compose_contracts.review_delivery import submit
    _, pack = example._cli("contract", "pack-review", example.cid, "--frames", "f01")
    data = draft(example, pack, pack).encode()
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: submit(Path(pack["pack_path"]), data), range(2)))
    assert {r["reused"] for r in results} == {False, True}
    assert Path(pack["suggested_report_path"]).read_bytes() == data
