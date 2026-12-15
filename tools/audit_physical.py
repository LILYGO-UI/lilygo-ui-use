#!/usr/bin/env python3
"""Independently validate saved release receipts and their PNGs. Does not touch a board."""

import argparse
import io
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from PIL import Image

root = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(root / "lilygo-ui-use/agent/python"), str(root / "lilygo-ui-use/tests/support")]
from calculator_panel.receipt import check_run, checked_png
from calculator_panel.task import Multiplication
from calculator_panel.verify import page_centers
from calculator_panel.visual import inspect, verify_state


def check(ok, message):
    if not ok:
        raise ValueError(message)


def receipt_dir(evidence, name, kind):
    summary = json.loads((evidence / f"{name}-release-{kind}.json").read_bytes())
    check(summary.get("outcome") == "PASS" and summary.get("device") == name, "failed or wrong-board " + kind)
    reported = Path(summary["receipt"])
    job = reported.parent.name
    check(str(UUID(job)) == job and reported.name == "receipt.json", "invalid receipt path")
    return job


def audit(evidence, name, runs):
    matrix = receipt_dir(evidence, name, "matrix")
    maps = receipt_dir(evidence, name, "maps")
    calculator = f"{name}-release-calculator.json"
    folder = evidence / "interactive" / matrix
    r = json.loads((folder / "receipt.json").read_bytes())
    task = Multiplication("8", "9")
    seq = task.states[:-1]
    check(
        r["outcome"] == "PASS"
        and r["device"] == name
        and r["rounds_per_orientation"] == 10
        and len(r["runs"]) == 20,
        "incomplete matrix",
    )
    directions = [v["orientation"] for v in r["runs"]]
    check(
        directions in (["portrait"] * 10 + ["landscape"] * 10, ["landscape"] * 10 + ["portrait"] * 10),
        "orientation order",
    )
    check(
        r["restored_orientation"] == r["initial_orientation"] == directions[0], "orientation was not restored"
    )
    check(set(r["management_entries"]) == {"portrait", "landscape"}, "missing local management entry")
    for mode, entry in r["management_entries"].items():
        dimensions = (568, 1232) if mode == "portrait" else (1232, 568)
        check(
            entry["foreground"] == "cc.lilygo.ui.Launcher" and entry["remote_tappable"] is False,
            "management entry policy",
        )
        check(
            entry["filename"] == mode + "-panel.png" and entry["source"] == "DRM primary scanout",
            "panel identity",
        )
        _, size = checked_png(folder, entry["filename"], entry["sha256"])
        x, y, w, h = entry["bounds"]
        check(
            size == dimensions
            and 0 <= x < x + w <= size[0]
            and 0 <= y < y + h <= size[1]
            and w >= 100
            and h >= 40,
            "management entry clipped",
        )
    frames = set()
    generations = set()
    formats = set()
    sources = set()
    counts = {}
    for i, run in enumerate(r["runs"]):
        mode = run["orientation"]
        number = i % 10 + 1
        size = (568, 1232) if mode == "portrait" else (1232, 568)
        counts[mode] = counts.get(mode, 0) + 1
        check(
            run["outcome"] == "PASS" and run["round"] == number and run["expression"] == task.expression,
            "unexpected round",
        )
        check(
            [a["key"] for a in run["actions"]] == list(task.keys)
            and [(a["formula"], a["value"]) for a in run["actions"]] == seq,
            "action sequence",
        )
        check(
            (run["observed"]["formula"].replace(" ", ""), run["observed"]["result"]) == task.states[-1]
            and (run["display_pixels"]["formula"], run["display_pixels"]["result"]) == task.states[-1],
            "semantic receipt",
        )
        ids = [a["frame_id"] for a in run["actions"]]
        for kind, app in [("result", "Calculator"), ("home", "Launcher")]:
            group = run[kind]
            filename = f"{mode}-{number}-{kind}.png"
            check(
                group["filename"] == filename and group["foreground"] == "cc.lilygo.ui." + app, "frame role"
            )
            data, actual = checked_png(folder, filename, group["sha256"])
            check(actual == size == (group["width"], group["height"]), "bad geometry")
            check(group["source"] == "DRM primary scanout", "non-physical frame")
            formats.add(group["pixel_format"])
            sources.add(group["source"])
            ids.append(group["frame"])
            check(group["generation"] not in generations, "reused foreground")
            generations.add(group["generation"])
            if kind == "result":
                with Image.open(io.BytesIO(data)) as im:
                    verify_state(inspect(im, check_keys=()), task.states[-1])
            else:
                check(
                    bool(page_centers(data, SimpleNamespace(rotation=0))[0]),
                    "missing Launcher page indicator in " + filename,
                )
        check(
            len(set(ids)) == 6
            and not frames.intersection(ids)
            and all(re.fullmatch("[0-9a-f]{32}", f) for f in ids),
            "frame reuse",
        )
        frames.update(ids)
    mf = evidence / "interactive" / maps / "receipt.json"
    mr = json.loads(mf.read_bytes())
    labels = ["Map", "Map北京", "Map北", "focus changed", "returned home"]
    check(
        mr["outcome"] == "PASS" and mr["device"] == name and [s["label"] for s in mr["steps"]] == labels,
        "Maps journey",
    )
    for idx, step in enumerate(mr["steps"]):
        check(
            step["foreground"] == ("cc.lilygo.ui.Maps" if idx < 4 else "cc.lilygo.ui.Launcher")
            and step["source"] == "DRM primary scanout",
            "Maps foreground",
        )
        src = Path(step["screenshot"])
        check(
            re.fullmatch("[0-9a-f]{32}", step["frame_id"]) and src.name == step["frame_id"] + ".png",
            "Maps frame path",
        )
        local = mf.parent if (mf.parent / src.name).is_file() else evidence / "frames"
        data, _ = checked_png(local, src.name, step["sha256"])
        if idx == 4:
            check(bool(page_centers(data, SimpleNamespace(rotation=0))[0]), "Maps Home image")
    c = json.loads((evidence / calculator).read_bytes())
    check(c["outcome"] == "PASS" and c["board"] == name and c["returned_home"] is True, "calculator journey")
    ctask = Multiplication.parse(c["expression"])
    check(
        len(c["delivered_images"]) == 2 and str(UUID(c["job_id"])) == c["job_id"],
        "missing delivered images or invalid job",
    )
    path = runs / c["job_id"] / "result.json"
    cr = json.loads(path.read_bytes())
    check_run(
        cr,
        path.parent,
        ctask,
        "current",
        c["job_id"],
        {"cm0": "T-Display-CM0", "k230": "T-Display-K230"}[name],
        cr["board_id"],
    )
    check(
        c["expression"] == ctask.expression and (c["formula"], c["result"]) == ctask.states[-1],
        "preset summary",
    )
    for file, dg in zip(["answer.png", "home.png"], c["delivered_images"]):
        data, _ = checked_png(path.parent, file, dg)
        if file == "answer.png":
            with Image.open(io.BytesIO(data)) as im:
                verify_state(inspect(im, check_keys=()), ctask.states[-1])
        else:
            check(bool(page_centers(data, SimpleNamespace(rotation=0))[0]), "preset Home image")
    return dict(
        outcome="PASS",
        matrix=f"interactive/{matrix}/receipt.json",
        rounds=counts,
        verified_images=40,
        unique_frame_ids=len(frames),
        source=sorted(sources),
        formats=sorted(formats),
        management_entries={
            mode: {
                "filename": val["filename"],
                "bounds": val["bounds"],
                "remote_tappable": val["remote_tappable"],
            }
            for mode, val in r["management_entries"].items()
        },
        restored_orientation=r["restored_orientation"],
        started=r["started"],
        finished=r["finished"],
        maps=f"interactive/{maps}/receipt.json",
        maps_verified_images=5,
        calculator=calculator,
        calculator_job=c["job_id"],
        expression=ctask.expression,
        observed_result=c["result"],
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence", type=Path, default=root / "lilygo-ui-use/evidence")
    parser.add_argument("--runs", type=Path, required=True, help="Directory containing the archived calculator jobs")
    args = parser.parse_args()
    evidence = args.evidence.resolve(strict=True)
    report = dict(outcome="PASS", boards={name: audit(evidence, name, args.runs.resolve()) for name in ("cm0", "k230")})
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
