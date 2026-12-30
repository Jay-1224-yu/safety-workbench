"""Build a review dataset and score baseline/candidate predictions without calling an AI service.

Use one or more workbench feedback JSON exports as input. Images remain in the
workbench and can only be opened by an authorized reviewer using image_url.
"""

import argparse
import json
import os
import re
from collections import defaultdict
from hashlib import sha256
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener

from backend.video.video_events import area, intersection, pairs


def field(prediction):
    return prediction.get("hazard_code") or prediction.get("code"), prediction.get("bbox")


def match(left, right):
    left_code, a = field(left)
    right_code, b = field(right)
    if left_code != right_code:
        return 0
    if a is None or b is None:
        return float(a is None and b is None)
    overlap = intersection(a, b)
    union = area(a) + area(b) - overlap
    return overlap / union if union and overlap / union >= 0.5 else 0


def collapse(items):
    unique = []
    for item in items:
        if not any(match(item, existing) for existing in unique):
            unique.append(item)
    return unique


def combine_samples(exports):
    latest = {}
    for export in exports:
        if export.get("version") != 1:
            raise ValueError("反馈导出格式不受支持。")
        for row in [*export["samples"], *export.get("withdrawn", [])]:
            # Multiple exports of the same task may contain revised labels.
            key = (row["task_id"], row["id"])
            if key not in latest or row["updated_at"] >= latest[key]["updated_at"]:
                latest[key] = row
    groups = defaultdict(list)
    hashes_by_frame = defaultdict(set)
    projects_by_image = defaultdict(set)
    for row in latest.values():
        if "snapshot" not in row:
            continue
        key = (row["task_id"], row["detail_id"], row["image_index"])
        digest = row["snapshot"]["sha256"]
        hashes_by_frame[key].add(digest)
        groups[row["project_id"], digest].append(row)
        projects_by_image[digest].add(row["project_id"])
    # A worksite stays in one partition. Exact duplicate images across worksites
    # are left out, so repeated evidence cannot carry labels across partitions.
    dataset = []
    skipped = defaultdict(int)
    for (project, digest), rows in sorted(groups.items()):
        rows.sort(key=lambda r: (r["snapshot"]["prediction_source"] != "original", not r["snapshot"]["audit_sample"],
                                  r["task_id"], r["detail_id"], r["image_index"]))
        snapshot = rows[0]["snapshot"]
        if len(projects_by_image[digest]) > 1 or any(len(hashes_by_frame[(r["task_id"], r["detail_id"], r["image_index"])]) > 1 for r in rows):
            skipped["changed_or_shared_image"] += 1
            continue
        positives = collapse([r["human"] for r in rows if r["label"] in ("accepted", "missed")])
        negatives = collapse([r["human"] for r in rows if r["label"] == "false_positive"])
        clear = any(r["label"] == "clear" for r in rows)
        if (clear and positives) or any(match(a, b) for a in positives for b in negatives):
            skipped["conflicting_reviews"] += 1
            continue
        if any(not item.get("bbox") and sum(field(p)[0] == field(item)[0] for p in snapshot["predictions"]) > 1
               for item in (*positives, *negatives)):
            skipped["unlocated_ambiguous_target"] += 1
            continue
        split = "evaluation" if sha256(project.encode()).digest()[0] < 64 else "development"
        dataset.append({
            "id": f"{project}:{digest}", "project_id": project, "split": split,
            "image_url": snapshot["image_url"], "sha256": snapshot["sha256"],
            "model": snapshot["model"], "prompt_revision": snapshot["prompt_revision"],
            "prediction_source": snapshot["prediction_source"], "audit_sample": snapshot["audit_sample"],
            "baseline": snapshot["predictions"], "positive": positives, "negative": negatives, "clear": clear,
        })
    return {"version": 1, "frames": dataset, "skipped": dict(skipped)}


def metrics(frames, predictions=None):
    records = defaultdict(lambda: dict(tp=0, fp=0, fn=0, unverified=0))
    tested, audited_clear = 0, 0
    for frame in frames:
        if predictions is not None and frame["id"] not in predictions:
            continue
        found = frame["baseline"] if predictions is None else predictions[frame["id"]]
        tested += 1
        audited_clear += frame["clear"]
        positives, negatives = frame["positive"], frame["negative"]
        linked = dict(pairs((match(p, target), i, j) for i, p in enumerate(found) for j, target in enumerate(positives)))
        for i, prediction in enumerate(found):
            code, _ = field(prediction)
            if i in linked:
                records[code]["tp"] += 1
            elif frame["clear"] or any(match(prediction, target) for target in (*negatives, *positives)):
                records[code]["fp"] += 1
            else:
                records[code]["unverified"] += 1
        for j, target in enumerate(positives):
            if j not in linked.values():
                records[field(target)[0]]["fn"] += 1
    for row in records.values():
        tp, fp, fn = row["tp"], row["fp"], row["fn"]
        row["recall_on_labeled_targets"] = round(tp / (tp + fn), 4) if tp + fn else None
        row["false_share_of_verified_predictions"] = round(fp / (tp + fp), 4) if tp + fp else None
    return {"frames": tested, "verified_clear_frames": audited_clear, "by_category": dict(sorted(records.items()))}


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_images(frames, directory, token, port):
    """Materialize exact evidence bytes through the authorized local report route."""
    directory.mkdir(parents=True, exist_ok=True)
    client = build_opener(NoRedirect())
    downloaded = 0
    for frame in frames:
        route, digest = frame["image_url"], frame["sha256"]
        if not re.fullmatch(r"/inspection/tasks/[a-zA-Z0-9_-]+/images/\d+/\d+", route) or not re.fullmatch(r"[a-f0-9]{64}", digest):
            raise ValueError("无效的本机证据引用。")
        destination = directory / (digest + ".image")
        if destination.is_file() and sha256(destination.read_bytes()).hexdigest() == digest:
            continue
        request = Request(f"http://127.0.0.1:{port}{route}", headers={"Authorization": "Bearer " + token})
        with client.open(request, timeout=15) as response:
            data = response.read(7 * 1024 * 1024 + 1)
        if len(data) > 7 * 1024 * 1024 or sha256(data).hexdigest() != digest:
            raise ValueError(f"证据内容与反馈快照不符：{frame['id']}")
        destination.write_bytes(data)
        downloaded += 1
    return downloaded


def valid_prediction(value):
    if not isinstance(value, dict) or not isinstance(field(value)[0], str) or not field(value)[0]:
        return False
    box = value.get("bbox")
    return box is None or (isinstance(box, list) and len(box) == 4 and
                           all(type(coord) is int and 0 <= coord <= 1000 for coord in box) and
                           box[0] < box[2] and box[1] < box[3])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    prepare = sub.add_parser("prepare", help="从小批次样本导出生成按项目切分的评测清单")
    prepare.add_argument("exports", type=Path, nargs="+")
    prepare.add_argument("-o", "--output", type=Path, required=True)
    materialize = sub.add_parser("images", help="使用本机授权访问令牌获取评测原始证据")
    materialize.add_argument("dataset", type=Path)
    materialize.add_argument("directory", type=Path)
    materialize.add_argument("--port", type=int, choices=range(1, 65536), metavar="PORT", default=18080)
    score = sub.add_parser("score", help="同一评测清单对比原判与候选输出")
    score.add_argument("dataset", type=Path)
    score.add_argument("--candidate", type=Path, help="JSON 对象，键为画面 ID，值为预测数组")
    score.add_argument("--split", choices=("development", "evaluation"), default="evaluation")
    args = parser.parse_args()
    if args.command == "prepare":
        dataset = combine_samples([read(p) for p in args.exports])
        args.output.write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({key: sum(f["split"] == key for f in dataset["frames"])
                          for key in ("development", "evaluation")}, ensure_ascii=False))
        return
    if args.command == "images":
        token = os.getenv("HAZARD_EVAL_TOKEN")
        if not token:
            parser.error("请在 HAZARD_EVAL_TOKEN 中提供有权查看原始证据的本机访问令牌。")
        print(f"已获取 {fetch_images(read(args.dataset)['frames'], args.directory, token, args.port)} 张原始证据。")
        return
    frames = [frame for frame in read(args.dataset)["frames"] if frame["split"] == args.split]
    if not frames:
        parser.error("该分区没有复核样本，请补充独立项目的已核实数据。")
    if args.candidate:
        candidate = read(args.candidate)
        if not isinstance(candidate, dict) or not all(isinstance(values, list) and all(valid_prediction(p) for p in values)
                                                      for values in candidate.values()):
            parser.error("候选输出应按画面 ID 提供类别编码和有效的 0–1000 定位框。")
        coverage = [frame for frame in frames if frame["id"] in candidate]
        if len(coverage) != len(frames):
            parser.error("候选输出未覆盖分区中的全部画面。无结果的画面请提供空数组。")
        result = {"split": args.split, "baseline": metrics(coverage), "candidate": metrics(coverage, candidate)}
    else:
        result = {"split": args.split, "baseline": metrics(frames)}
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
