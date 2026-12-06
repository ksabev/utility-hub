"""Parse each downloaded PDF once; the result is cached as a .json sidecar
keyed by the parser's VERSION, so a parser fix re-parses everything."""
import json


def parsed(path, parser, log):
    side = path.with_suffix(".json")
    if side.exists():
        try:
            cached = json.loads(side.read_text())
            if cached.get("_v") == parser.VERSION:
                return cached.get("data")
        except ValueError:
            pass
    try:
        data = parser.parse(path)
    except Exception as e:
        log.warning(f"Cannot parse {path.name}: {e}")
        data = None
    side.write_text(json.dumps({"_v": parser.VERSION, "data": data}, ensure_ascii=False))
    return data
