"""Notices on the status pages of the providers the checks go through (Statuspage.io format)."""
import re

POP_RE = re.compile(r"\(([A-Z]{3})\)\s*$")
SERIOUS = ("major", "critical")


def _pop(name):
    match = POP_RE.search(name or "")
    return match.group(1) if match else None


def pop_names(summary):
    """{"GIG": "Rio de Janeiro, Brazil"} from components named like "Rio de Janeiro, Brazil - (GIG)"."""
    names = {}
    for c in summary.get("components", []):
        code = _pop(c["name"])
        if code:
            names[code] = re.sub(r"\s*-?\s*\([A-Z]{3}\)\s*$", "", c["name"])
    return names


def notices(summary, pops, filtered):
    """What the page reports right now that can affect this connection.

    filtered: only notices about `pops` (data centers this connection uses) count, plus incidents serious
    enough to be global; Cloudflare always has a dozen PoPs in maintenance somewhere.
    """
    pops = set(pops)

    def relevant(entry):
        touched = {_pop(c["name"]) for c in entry.get("components", [])} | {code for code in pops if code in entry["name"]}
        return not filtered or bool(touched & pops)

    found, covered = [], set()
    for i in summary.get("incidents", []):
        if relevant(i) or i.get("impact") in SERIOUS:
            found.append({"kind": "incident", "name": i["name"], "status": i["status"],
                          "impact": i.get("impact"), "url": i.get("shortlink")})
            covered |= {_pop(c["name"]) for c in i.get("components", [])} | {code for code in pops if code in i["name"]}
    for m in summary.get("scheduled_maintenances", []):
        if m["status"] == "in_progress" and relevant(m):
            found.append({"kind": "maintenance", "name": m["name"], "status": m["status"],
                          "until": m.get("scheduled_until"), "url": m.get("shortlink")})
            covered |= {_pop(c["name"]) for c in m.get("components", [])} | {code for code in pops if code in m["name"]}
    for c in summary.get("components", []):
        code = _pop(c["name"])
        if code in pops and code not in covered and c["status"] != "operational":
            found.append({"kind": "component", "name": c["name"], "status": c["status"]})
    return found
