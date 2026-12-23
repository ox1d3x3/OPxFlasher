"""What OPxFlasher knows about the apps on a phone, for whoever has to decide: an AI, or you.

The built-in lists (src/opx/debloat) say for each app what it is, what it does and whether to be careful. Matched
against a phone they become advice: what can go at a level, what to ask about first, what nobody has looked at yet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from opx import apps as ap

# list file (without the number) -> the level or the extra group it stands for
LEVEL_FILES = {"minimal": "safe", "recommended": "recommended", "aggressive": "aggressive"}
GROUP_FILES = {"third-party-apps": "china_apps", "breeno-ai": "ai", "heytap-ecosystem": "china_services",
               "google-extras": "google"}
LEVELS = ("safe", "recommended", "aggressive")
GROUPS = {"google": "optional Google apps (YouTube, Photos, Drive, Gemini...)",
          "ai": "the Breeno assistant and AI features",
          "china_services": "HeyTap / OPPO services that only matter in China",
          "china_apps": "preinstalled Chinese apps (Douyin, Weibo, JD...)"}
_LINE = re.compile(r"^(\S+)\s+#\s*([^:]+):\s*(.*?)\s*(\[caution\])?\s*$")


@dataclass
class Known:
    package: str
    name: str
    what: str
    category: str
    caution: bool = False
    level: str = ""  # the first level that removes it; "" = only in an extra group
    groups: set[str] = field(default_factory=set)

    def line(self) -> str:
        return f"{self.package} = {self.name}: {self.what}" + (" [careful]" if self.caution else "")


@lru_cache(maxsize=1)
def catalog() -> dict[str, Known]:
    """Every app in the built-in lists."""
    out: dict[str, Known] = {}
    for _title, _about, path in ap.builtin_lists():
        level = next((v for k, v in LEVEL_FILES.items() if path.stem.endswith(k)), "")
        group = next((v for k, v in GROUP_FILES.items() if path.stem.endswith(k)), "")
        category = ""
        for raw in path.read_text("utf-8").splitlines():
            if m := re.match(r"^# --- (.*) ---$", raw):
                category = m[1]
            elif not raw.startswith("#") and raw.strip():
                m = _LINE.match(raw)
                name, what, caution = (m[2].strip(), m[3], bool(m[4])) if m else (raw.split()[0], "", False)
                pkg = raw.split("#", 1)[0].strip()
                k = out.setdefault(pkg, Known(pkg, name, what, category, caution))
                k.caution = k.caution or caution
                if level and (not k.level or LEVELS.index(level) < LEVELS.index(k.level)):
                    k.level = level
                if group:
                    k.groups.add(group)
    return out


def describe(package: str) -> str:
    """"com.x = Name: what it does", or just the package when nobody described it."""
    k = catalog().get(package)
    return k.line() if k else package


_FILLER = {"the", "my", "a", "an", "app", "apps", "and", "all", "any", "of", "for", "service", "services", "please"}


def matches(package: str, words: list[str], names_only: bool = False) -> bool:
    """Does one of these mean this app? A package name, or words ("the wallet") from its name, description or
    category; names_only leaves the description and category out."""
    k = catalog().get(package)
    text = " ".join((k.name,) if names_only else (k.name, k.what, k.category)).lower() if k else ""
    parts = re.split(r"[._]", package.lower())
    for w in words:
        w = w.strip().lower()
        if "." in w:
            if package.lower() == w:
                return True
            continue
        tokens = [t for t in re.findall(r"\w+", w) if t not in _FILLER]
        if tokens and all(re.search(rf"\b{re.escape(t)}", text) or t in parts for t in tokens):
            return True
    return False


@dataclass
class Advice:
    remove: list[Known] = field(default_factory=list)
    ask_first: list[tuple[Known, str]] = field(default_factory=list)
    kept: list[Known] = field(default_factory=list)  # because the user wants them
    in_use: list[tuple[Known, str]] = field(default_factory=list)  # the keyboard, home screen ... of this phone
    unknown: list[str] = field(default_factory=list)  # on the phone, removable, in none of the lists
    gone: int = 0  # already removed
    protected: int = 0


def advise(apps: list[ap.App], level: str = "recommended", groups: list[str] | None = None,
           keep: list[str] | None = None, default_apps: dict[str, str] | None = None) -> Advice:
    """The built-in lists, matched against this phone."""
    wanted = LEVELS[:LEVELS.index(level) + 1]
    out = Advice()
    for a in apps:
        k = catalog().get(a.package)
        if a.keep:
            out.protected += 1
            if k and default_apps and a.package in default_apps:
                out.in_use.append((k, a.keep))
        elif k is None:
            if not a.removed and not a.user_app:
                out.unknown.append(a.package)
        elif k.level in wanted or k.groups & set(groups or []):
            if a.removed or a.disabled:
                out.gone += 1
            elif matches(a.package, keep or []):
                out.kept.append(k)
            elif default_apps and a.package in default_apps:
                out.ask_first.append((k, f"it's {default_apps[a.package]}: choose another one first"))
            elif a.user_app:
                out.ask_first.append((k, "installed as a normal app: maybe the user's own choice, and to have it back they "
                                         "install it again from a store"))
            else:
                out.remove.append(k)
    out.remove.sort(key=lambda k: (k.category, k.name))
    return out


def by_category(items: list[Known]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for k in items:
        out.setdefault(k.category or "Other", []).append(k.line())
    return out
