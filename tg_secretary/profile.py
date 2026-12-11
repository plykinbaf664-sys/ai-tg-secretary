from hashlib import sha256

from .policy import checked_answer


def approved_profile(profile_path, policy_path, version, approval):
    profile = profile_path.read_text(encoding="utf-8")
    policy = policy_path.read_text(encoding="utf-8")
    if not version.strip() or not approval.strip():
        raise ValueError("approval_reference_required")
    catalog = profile.partition("## Каталог подтверждённых предложений")[2].partition("\n## ")[0]
    guidance = policy.partition("## Стиль и прозрачность")[2].partition("## Утверждаемые параметры")[0]
    if not catalog.strip() or not guidance.strip():
        raise ValueError("invalid_profile_or_policy")
    offers = {}
    for line in catalog.splitlines():
        cells = [part.strip() for part in line.strip().strip("|").split("|")]
        if len(cells) != 6 or cells[0] in ("Предложение", "---") or cells[5] in ("", "—", "-"):
            continue
        for suffix, index in (("description", 2), ("terms", 3), ("next_step", 4)):
            value = cells[index]
            if value not in ("", "—", "-"):
                offers[f"{cells[0]}:{suffix}"] = value
    instructions = "\n".join(line.strip()[2:] for line in guidance.splitlines() if line.strip().startswith("- "))
    if not instructions or len(instructions) > 3000 or len(offers) > 24 or any(len(x) > 700 for x in offers.values()):
        raise ValueError("invalid_profile_or_policy")
    for phrase in offers.values():
        checked_answer(phrase, offers, False)
    return {"version": version, "approval_ref": approval, "instructions": instructions,
            "offers": offers, "profile_digest": sha256(profile.encode()).hexdigest(),
            "policy_digest": sha256(policy.encode()).hexdigest()}
