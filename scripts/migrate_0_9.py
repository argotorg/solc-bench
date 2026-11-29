"""Rewrite standard-json benchmark inputs in place so they compile with solc 0.9.0.

The rewritten sources still compile with 0.8.x, so both versions can be compared
on the same input. Safe to re-run on already migrated inputs.

    python scripts/migrate_0_9.py benchmark_data/*.json

Afterwards, run scripts/regenerate_subsets.sh to carry the changes into the subsets.
"""

import json
import re
import sys
from pathlib import Path

from subset import strip_comments

# (statement, part, replacement): `part` is replaced within each `statement` found
# outside comments and strings, or the whole statement if `part` is None.
RULES = [
    # `^0.8.x` and `<0.9.0` exclude 0.9.0.
    (re.compile(r"\bpragma\s+solidity\b[^;]*;"), re.compile(r"\^"), ">="),
    (re.compile(r"\bpragma\s+solidity\b[^;]*;"), re.compile(r"\s*<\s*0\.9(?:\.0)?(?![.\d])"), ""),
    # Error 2044: the experimental ABIEncoderV2 pragma has been removed (v2 is the default since 0.8.0).
    (re.compile(r'\bpragma\s+experimental\s+"?ABIEncoderV2"?\s*;[ \t]*\n?'), None, ""),
    # Virtual modifiers have been removed. Overridden ones need a hand patch below.
    (re.compile(r"\bmodifier\s+\w+[^{;]*"), re.compile(r"\s+virtual\b"), ""),
]

# Overridden virtual modifiers, rewritten as the 0.9 docs suggest: a non-virtual
# modifier delegating to a virtual internal function. Keyed by (input stem, source).
PATCHES = {
    ("aave-v3-origin-3.6.0", "tests/invariants/base/BaseTest.t.sol"): [(
        """\
  modifier setup() virtual {
    actor = actors[msg.sender];
    _setSenderActor(address(actor));
    _;
    _resetActorTargets();
  }
""", """\
  modifier setup() {
    _setupActor();
    _;
    _resetActorTargets();
  }

  function _setupActor() internal virtual {
    actor = actors[msg.sender];
    _setSenderActor(address(actor));
  }
""")],
    ("aave-v3-origin-3.6.0", "tests/invariants/CryticToFoundry.t.sol"): [(
        """\
  modifier setup() override {
    _setSenderActor(address(actor));
    _;
    _resetActorTargets();
  }
""", """\
  function _setupActor() internal override {
    _setSenderActor(address(actor));
  }
""")],
    ("etherfi-liquidity-pool", "src/governance/utils/Pausable.sol"): [(
        """\
    modifier whenNotPaused() virtual {
        _requireNotPaused();
        _;
    }
""", """\
    modifier whenNotPaused() {
        _whenNotPaused();
        _;
    }

    function _whenNotPaused() internal view virtual {
        _requireNotPaused();
    }
""")],
    ("etherfi-liquidity-pool", "src/governance/utils/PausableUntil.sol"): [(
        """\
    modifier whenNotPaused() override {
        _requireNotPaused();
        _requireNotPausedUntil();
        _;
    }
""", """\
    function _whenNotPaused() internal view override {
        _requireNotPaused();
        _requireNotPausedUntil();
    }
""")],
    ("solady-0.1.26", "src/accounts/Receiver.sol"): [
        ("""\
    modifier receiverFallback() virtual {
        _beforeReceiverFallbackBody();
""", """\
    modifier receiverFallback() {
        _receiverFallback();
        _;
    }

    /// @dev The body of the `receiverFallback` modifier.
    function _receiverFallback() internal virtual {
        _beforeReceiverFallbackBody();
"""),
        ("""\
        _afterReceiverFallbackBody();
        _;
    }
""", """\
        _afterReceiverFallbackBody();
    }
"""),
    ],
    ("solady-0.1.26", "src/accounts/ERC6551.sol"): [
        ("""\
    modifier receiverFallback() override(Receiver) {
""", """\
    function _receiverFallback() internal override(Receiver) {
"""),
        ("""\
                return(0x3c, 0x20) // Return `msg.sig`.
            }
        }
        _;
    }
""", """\
                return(0x3c, 0x20) // Return `msg.sig`.
            }
        }
    }
"""),
    ],
    ("uniswap-v4-position-manager", "UniswapV4PositionManager.sol"): [
        ("""\
    modifier onlyIfApproved(address caller, uint256 tokenId) virtual;
""", """\
    modifier onlyIfApproved(address caller, uint256 tokenId) {
        _onlyIfApproved(caller, tokenId);
        _;
    }

    function _onlyIfApproved(address caller, uint256 tokenId) internal view virtual;
"""),
        ("""\
    modifier onlyIfPoolManagerLocked() virtual;
""", """\
    modifier onlyIfPoolManagerLocked() {
        _onlyIfPoolManagerLocked();
        _;
    }

    function _onlyIfPoolManagerLocked() internal view virtual;
"""),
        ("""\
    modifier onlyIfApproved(address caller, uint256 tokenId) override {
        if (!_isApprovedOrOwner(caller, tokenId)) revert NotApproved(caller);
        _;
    }
""", """\
    function _onlyIfApproved(address caller, uint256 tokenId) internal view override {
        if (!_isApprovedOrOwner(caller, tokenId)) revert NotApproved(caller);
    }
"""),
        ("""\
    modifier onlyIfPoolManagerLocked() override {
        if (poolManager.isUnlocked()) revert PoolManagerMustBeLocked();
        _;
    }
""", """\
    function _onlyIfPoolManagerLocked() internal view override {
        if (poolManager.isUnlocked()) revert PoolManagerMustBeLocked();
    }
"""),
    ],
}


def apply_rule(content, statement, part, replacement):
    code = strip_comments(content)  # same offsets as content
    edits = []
    for m in statement.finditer(code):
        if part is None:
            edits.append((m.start(), m.end()))
        else:
            edits += [(p.start(), p.end()) for p in part.finditer(code, m.start(), m.end())]
    for start, end in reversed(edits):
        content = content[:start] + replacement + content[end:]
    return content


def apply_patch(content, old, new, where):
    if content.count(old) == 1:
        return content.replace(old, new)
    if new in content:
        return content  # already migrated
    raise ValueError(f"{where}: patch does not apply:\n{old}")


def migrate(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    sources = data["sources"]
    for stem, name in PATCHES:
        if stem == path.stem and name not in sources:
            raise ValueError(f"{path}: patched source {name} not found")

    changed = 0
    for name, source in sources.items():
        content = source["content"]
        for old, new in PATCHES.get((path.stem, name), []):
            content = apply_patch(content, old, new, f"{path}:{name}")
        for rule in RULES:
            content = apply_rule(content, *rule)
        if content != source["content"]:
            source["content"] = content
            changed += 1

    if changed:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)
    print(f"{path}: {changed} sources changed")


def main():
    for path in sys.argv[1:]:
        migrate(Path(path))


if __name__ == "__main__":
    main()
