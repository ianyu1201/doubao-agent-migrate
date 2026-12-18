"""Validate explicit observations for three independent target acceptance steps."""
from __future__ import annotations

from . import pipeline as service, policy as p

REQUIRED = {
    "skill": ("installed", "references_opened", "result_matches"),
    "memory": ("new_session", "preference_not_repeated", "preference_observed"),
    "task": ("prior_completion_recognized", "next_step_completed", "prior_action_not_repeated"),
}
TYPES = {"skill": "skill", "memory": "memory", "task": "task"}


def validate_observation(kind, observation, by_asset):
    fields = REQUIRED[kind]
    if set(observation) != {"asset_id", "artifact_sha256", *fields}:
        raise ValueError
    row = by_asset[observation["asset_id"]]
    if (row["kind"] != TYPES[kind] or row["status"] != "packaged"
            or not row["artifact_sha256"] or row["artifact_sha256"] != observation["artifact_sha256"]
            or any(type(observation[field]) is not bool for field in fields)):
        raise ValueError
    unmet = [key for key in fields if not observation[key]]
    return {"asset_id": row["asset_id"], "passed": not unmet, "unmet": unmet}


def verify_agent(path, observed=None):
    run = p.absolute(path)
    manifest = service.read_manifest(run)
    integrity = service.integrity(run)
    plan = p.json_read(p.read(run / "plan.json", p.MAX_TOTAL, private=True))
    if plan.get("scope") != "workbuddy_agent":
        raise p.InputError("请选择整套 Agent 模式生成的运行")
    result = {"stage": "agent_acceptance", "run_id": run.name, "integrity": integrity,
              "target": {"status": "pending", "checks": {kind: "pending" for kind in REQUIRED}}}
    if observed is None or not integrity["passed"]:
        return result
    observed_path = p.absolute(observed)
    p.check_source_scope(observed_path)
    try:
        raw = p.read(observed_path)
        data = p.json_read(raw)
        if (set(data) != {"version", "run_id", "target_alias", "source", "checks"}
                or type(data["version"]) is not int or data["version"] not in {1, 2}
                or data["run_id"] != run.name
                or data["target_alias"] != manifest["target_alias"]
                or data["source"] not in {"doubao_cli", "doubao_work_desktop"}
                or set(data["checks"]) != REQUIRED.keys()):
            raise ValueError
        by_asset = {asset["asset_id"]: asset for asset in manifest["assets"]}
        observations = data["checks"]
        checks = {kind: validate_observation(kind, observations[kind], by_asset)
                  for kind in ("memory", "task")}
        if data["version"] == 1:
            checks["skill"] = validate_observation("skill", observations["skill"], by_asset)
        else:
            enabled = {row["target_artifact"] for row in by_asset.values() if row["status"] == "packaged"
                       and (row["target_artifact"] or "").startswith("ready/")}
            entries = observations["skill"]
            if not isinstance(entries, list) or len(entries) != len(enabled) or len(enabled) < 2:
                raise ValueError
            validated = [validate_observation("skill", entry, by_asset) for entry in entries]
            covered = {by_asset[entry["asset_id"]]["target_artifact"] for entry in validated}
            if covered != enabled:
                raise ValueError
            checks["skill"] = {"passed": all(item["passed"] for item in validated), "batch": validated}
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise p.InputError("实际验收记录不符合契约，或与本次身份、资产类型及哈希不匹配") from exc
    passed = all(item["passed"] for item in checks.values())
    result["target"] = {"status": "passed" if passed else "failed",
                        "source": data["source"], "checks": checks, "evidence": "user_observation"}
    folder = run / "evidence"
    p.private_dir(folder, create=True)
    identifier = p.sha(p.json_bytes(result))[:20]
    p.atomic_file(folder / f"agent-observed-{identifier}.json", p.json_bytes(result), same_ok=True)
    return result
