"""Offline search of the bundled public-apis snapshot."""
import json
from pathlib import Path


def search(args):
    rows = json.loads((Path(__file__).with_name("skills") / "public-apis.json").read_text(encoding="utf-8"))
    if args == ["--categories"]:
        print("\n".join(sorted({row[0] for row in rows})))
        return 0
    flags = {s for s in args if s.startswith("--")}
    words = " ".join(s for s in args if s not in flags).casefold().split()
    if not words or flags - {"--https", "--no-auth"}:
        raise ValueError("ryo apis <query> [--https] [--no-auth] | --categories")
    count = 0
    for category, name, url, desc, auth, https, cors in rows:
        if "--https" in flags and https != "Yes":
            continue
        if "--no-auth" in flags and auth != "No":
            continue
        text = f"{category} {name} {desc}".casefold()
        if all(word in text for word in words):
            print(f"{name} · {category} · Auth={auth} HTTPS={https} CORS={cors}\n  {desc}\n  {url}")
            count += 1
            if count == 15:
                break
    if not count:
        print("Совпадений нет. Попробуй другое английское слово.")
    return 0
