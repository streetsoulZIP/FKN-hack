"""Проверить локальные результаты живого запуска AK_solve повторным исполнением."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "solutions" / "ak_solve_baseline"
sys.path.insert(0, str(BASE / "engine"))

from core import load_target  # noqa: E402
from harness import load_config  # noqa: E402
from local_agent import LocalTools  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("batch_id")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    batch_path = BASE / ".runs" / args.batch_id / "batch.json"
    batch = json.loads(batch_path.read_text(encoding="utf-8"))
    if batch["status"] not in ("complete", "partial"):
        raise ValueError("Пакет ещё не завершён")

    rows = []
    totals = Counter()
    skills = Counter()
    statuses = Counter()
    with tempfile.TemporaryDirectory(prefix="ak-solve-verify-") as scratch:
        for task_id, profile in sorted(batch["profiles"].items(), key=lambda item: int(item[0])):
            profile_dir = BASE / "profiles" / f"task_{task_id}"
            config = load_config(profile_dir)
            run_dir = Path(profile["run_dir"])
            state = json.loads((run_dir / "task.json").read_text(encoding="utf-8"))
            if state["model_calls"] != profile["model_calls"]:
                raise ValueError(f"Не совпало число обращений: задача {task_id}")
            if (state["model"]["model"] != "qwen/qwen3-coder-next:parasail"
                    or state["model"]["endpoint"] != "https://api.nano-gpt.com/api/v1/chat/completions"):
                raise ValueError(f"Иная модель или API: задача {task_id}")
            for pair, entry in profile["programs"].items():
                statuses[entry["status"]] += 1
                session_path = run_dir / "programs" / pair / "session.json"
                if session_path.is_file():
                    session = json.loads(session_path.read_text(encoding="utf-8"))
                    skills.update(session.get("skills", []))
                    for turn in session.get("turns", []):
                        usage = turn.get("usage") or {}
                        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                            totals[key] += usage.get(key, 0)
                        totals["cost_usd"] += usage.get("cost", 0)
                        totals["usage_turns"] += bool(usage)
                if entry["status"] != "saved_locally":
                    continue
                target = load_target(ROOT / "official" / "problems", *map(int, pair.split("-")))
                evidence_path = Path(entry["evidence"])
                candidate_path = Path(entry["candidate"])
                evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
                data = candidate_path.read_bytes()
                checks = evidence["checks"]
                if (evidence["pair"] != pair or evidence["source_hashes"] != target.source_hashes()
                        or hashlib.sha256(data).hexdigest() != evidence["input_sha256"]
                        or len(checks) != 2 or not all(check["confirmed"] for check in checks)
                        or checks[0]["status"] != checks[1]["status"]):
                    raise ValueError(f"Повреждённое свидетельство: {pair}")
                tools = LocalTools(target, Path(scratch) / pair, timeout=config["program_timeout"],
                                   max_input_bytes=config["max_input_bytes"], shared_skills=[])
                fresh = tools.check(data)
                if not fresh["confirmed"] or fresh["status"] != checks[0]["status"]:
                    raise ValueError(f"Повторная проверка не подтвердила {pair}: {fresh['status']}")
                rows.append({"pair": pair, "status": fresh["status"],
                             "input_sha256": evidence["input_sha256"],
                             "skills": evidence.get("skills", [])})

    if (len(rows) != batch["locally_confirmed_pairs"] or sum(statuses.values()) != 50
            or totals["usage_turns"] != batch["model_calls"]):
        raise ValueError("Не совпало число программ или входов")
    summary = {
        "batch_id": args.batch_id, "scope": "local_only", "status": batch["status"],
        "model": "qwen/qwen3-coder-next:parasail", "model_calls": batch["model_calls"],
        "locally_confirmed_pairs": len(rows), "program_statuses": dict(statuses),
        "skills_used_by_program": dict(skills), "usage": dict(totals), "verified_pairs": rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: summary[key] for key in ("batch_id", "model_calls", "locally_confirmed_pairs",
                                                      "program_statuses", "skills_used_by_program", "usage")},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
