"""Owner feedback and evidence-linked profile history."""
import json
from pathlib import Path
from utils.atomic_io import write_json_atomic


def load_reviews(profile_path):
    path = review_path(profile_path)
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}


def review_path(profile_path):
    profile = Path(profile_path)
    return profile.parent / "reviews" / profile.name


def save_review(profile_path, statement, status, note):
    reviews = load_reviews(profile_path)
    reviews[statement] = {"status": status, "note": note}
    write_json_atomic(str(review_path(profile_path)), reviews)


def claims_in(value):
    if isinstance(value, list):
        for item in value:
            yield from claims_in(item)
    elif isinstance(value, dict):
        refs = value.get("evidence_ids")
        if isinstance(value.get("statement"), str) and isinstance(refs, list) and refs and all(isinstance(ref, str) for ref in refs):
            yield value
        else:
            for item in value.values():
                yield from claims_in(item)


def reviewed_model(model, reviews):
    # Existing structured profiles can predate mandatory claim references.
    evidence = model.get("evidence", [])
    allowed = {item.get("id") for item in evidence if isinstance(item, dict)}
    def grounded(value):
        if isinstance(value, dict):
            if "statement" in value:
                statement = value["statement"]
                refs = value.get("evidence_ids")
                if (not isinstance(statement, str) or not isinstance(refs, list) or not refs
                        or not all(isinstance(ref, str) and ref in allowed for ref in refs)
                        or value.get("judgment_type") not in ("明确事实", "重复行为", "推测")
                        or value.get("confidence") not in ("高", "中", "低")
                        or reviews.get(statement, {}).get("status") in ("不准确", "已过时")):
                    return None
                return {k: value[k] for k in ("statement", "judgment_type", "confidence", "evidence_ids")}
            return {k: entry for k, v in value.items() if (entry := grounded(v)) is not None}
        if isinstance(value, list):
            return [entry for v in value if (entry := grounded(v)) is not None]
        return None

    result = {k: v if k in ("uncertainty", "evidence") else grounded(v) for k, v in model.items()}
    if reviews:
        result["owner_feedback"] = reviews
    return result
