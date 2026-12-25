"""The A2A Agent Card served at ``/.well-known/agent-card.json``.

Provisional: the A2A 1.0 field names used here (``supportedInterfaces``,
``securitySchemes``/``securityRequirements`` and the proto-JSON wrapper around
the bearer scheme) are best-effort from the plan and MUST be re-validated
against the official A2A 1.0 specification before relying on them on the wire.

The card is public and deliberately minimal: it names the one interface URL
from config and nothing else about the deployment - no hosts, tools or paths.
"""

from ..config import A2aConfig
from .rpc import A2A_VERSION

_SKILLS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "supervisor": ("Supervisor", "Plans and routes work to the other staff agents.", ()),
    "ops": ("Ops", "Checks local services and reports system state.", ()),
    "researcher": (
        "Researcher",
        "Researches questions using web search and the local knowledge base, citing sources.",
        (),
    ),
    "drafter": (
        "Draft",
        "Writes drafts and briefings for approval.",
        ("drafting",),
    ),
    "executor": ("Executor", "Carries a bounded task end to end and reports the result.", ()),
    "reviewer": (
        "Reviewer",
        "Reviews work read-only - diffs, files and test output - with an "
        "APPROVE or CHANGES NEEDED verdict.",
        (),
    ),
    "fixer": ("Fixer", "Diagnoses defects and prepares the smallest correct fix.", ()),
    "post-ideator": ("Post Ideator", "Turns a progress digest into post ideas for review.", ()),
}

_SECURITY_SCHEME = "bearerAuth"


def _skill(role: str) -> dict:
    name, description, tags = _SKILLS.get(
        role,
        (
            role.replace("-", " ").replace("_", " ").title(),
            "Staff agent available over A2A.",
            (),
        ),
    )
    skill = {"id": role, "name": name, "description": description}
    if tags:
        skill["tags"] = list(tags)
    return skill


def agent_card(cfg: A2aConfig) -> dict:
    """Build the Agent Card for the skills exposed in ``cfg``."""
    return {
        "name": cfg.card_name,
        "description": cfg.card_description,
        "version": cfg.card_version,
        "supportedInterfaces": [
            {
                "url": cfg.public_url,
                "protocolBinding": "JSONRPC",
                "protocolVersion": A2A_VERSION,
            }
        ],
        "capabilities": {"streaming": cfg.streaming, "pushNotifications": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/markdown"],
        "skills": [_skill(role) for role in cfg.exposed_skills],
        "securitySchemes": {
            _SECURITY_SCHEME: {"httpAuthSecurityScheme": {"scheme": "bearer"}}
        },
        "securityRequirements": [{_SECURITY_SCHEME: []}],
    }
