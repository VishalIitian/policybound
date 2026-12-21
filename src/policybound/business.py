"""A business: one folder with everything that makes one shop different from another.

    businesses/<name>/
      policy.toml   the rules (validated on load; the tools enforce them)
      policy.md     the written policy, generated from policy.toml
      help/*.md     help-centre pages the agent can search
      demo.toml     synthetic customers and orders for the demo and the evals (optional for a real shop)

Two ship with the package: kitebird (an electronics, home and clothing shop) and glowleaf (a skincare brand with
stricter rules). Any other folder with the same layout works too: `--business path/to/folder`.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from .help import HelpIndex
from .policy import Policy, PolicyError, load_policy

BUSINESSES = Path(__file__).parent / "businesses"
DEFAULT_BUSINESS = "kitebird"


@dataclass
class Business:
    name: str
    root: Path
    policy: Policy
    help: HelpIndex
    demo: dict = field(default_factory=dict)

    @property
    def policy_md(self) -> Path:
        return self.root / "policy.md"

    @property
    def default_db(self) -> Path:
        return Path("data") / f"{self.name}.db"

    @property
    def demo_accounts(self) -> list[dict]:
        return list(self.demo.get("demo_accounts", []))


def available() -> list[str]:
    return sorted(p.name for p in BUSINESSES.iterdir() if (p / "policy.toml").exists())


def _folder(name_or_path: str | Path) -> Path:
    candidate = Path(name_or_path)
    if (candidate / "policy.toml").exists():
        return candidate
    bundled = BUSINESSES / str(name_or_path)
    if (bundled / "policy.toml").exists():
        return bundled
    raise PolicyError(f"no business called {name_or_path!r}: use one of {available()} or a folder with a "
                      "policy.toml")


def _check_demo(policy: Policy, demo: dict, source: Path) -> None:
    """The demo data has to fit the policy: every product category is one the policy knows."""
    known = set(policy.store.categories)
    unknown = sorted({p["category"] for p in demo.get("products", [])} - known)
    if unknown:
        raise PolicyError(f"{source}: products use categories {unknown} that policy.toml's store.categories "
                          f"doesn't list ({sorted(known)})")


@cache
def load_business(name_or_path: str | Path = DEFAULT_BUSINESS) -> Business:
    root = _folder(name_or_path).resolve()
    policy = load_policy(root / "policy.toml")
    demo: dict = {}
    if (root / "demo.toml").exists():
        try:
            demo = tomllib.loads((root / "demo.toml").read_text())
        except tomllib.TOMLDecodeError as e:
            raise PolicyError(f"{root / 'demo.toml'}: not valid TOML: {e}") from e
        _check_demo(policy, demo, root / "demo.toml")
    return Business(name=root.name, root=root, policy=policy, help=HelpIndex.from_dir(root / "help"), demo=demo)
