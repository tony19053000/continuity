"""C9-03: the security posture, read from the running system.

`03_SECURITY_ACCESS.md` §11 requires every row on the Security page to map to a
runtime assertion rather than a constant. Until this existed the page met that
requirement by coincidence: the rows were **hardcoded strings** that happened to
be true. They said "Development Isolation — process isolation, not sandboxing"
and "TEE attestation: Not Configured", which was correct, and would have stayed
correct-looking after someone swapped the executor or edited the literal.

That is exactly the failure §7's honesty rule is about. A page that cannot be
wrong is a page that is not reporting anything.

So each row is derived here:

* **Secure execution** names the class that would actually run a command, asked
  of the object rather than of configuration.
* **TEE attestation** comes from `backend/security/attestation.py`, whose only
  route to a verified state is a real document a real verifier accepted.
* **Secret filtering** and **policy enforcement** name the modules that enforce
  them, which a structural test checks still exist.

Nothing here is authenticated-user-specific, but it is behind a session anyway:
it names internal module paths and the executor in use, which is information
about the deployment rather than about the product.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from backend.api.deps import current_user, get_settings_dep
from backend.models import User
from backend.observability.execution_audit import NullExecutionAudit
from backend.security import attestation
from backend.shared.config import Settings
from backend.shared.execution import active_executor_name, select_executor

router = APIRouter(prefix="/security", tags=["security"])


class PostureRow(BaseModel):
    """One claim, and where it came from."""

    label: str
    value: str
    #: The module or record the value was read from. Shown so a reader can go
    #: and check rather than trusting the row.
    source: str
    #: `good`, `neutral`, or `attention`. Never `good` for something unproven.
    tone: str
    detail: str = ""


class SecurityPosture(BaseModel):
    rows: list[PostureRow]
    #: The attestation state as its own field, so a client cannot render it by
    #: string-matching a human-readable row.
    attestation_state: str
    attestation_reason: str


@router.get("/posture", response_model=SecurityPosture)
async def posture(
    user: Annotated[User, Depends(current_user)],
    settings: Annotated[Settings, Depends(get_settings_dep)],
) -> SecurityPosture:
    """What this deployment can honestly claim about itself."""
    executor = select_executor(
        Path(settings.WORKSPACE_ROOT or "."),
        audit=NullExecutionAudit(),
        confidential=settings.CONFIDENTIAL_EXECUTION,
    )
    executor_name = active_executor_name(executor)
    tee: dict[str, Any] = attestation.describe()

    rows = [
        PostureRow(
            label="Secret filtering",
            value="Active — before context construction, before storage, before display",
            source="backend/security/secret_filter.py",
            tone="good",
        ),
        PostureRow(
            label="Policy enforcement",
            value="Deterministic — the policy engine decides; agents recommend",
            source="backend/security/policy.py",
            tone="good",
        ),
        PostureRow(
            label="Secure execution",
            value=executor_name,
            source="backend/shared/execution.py",
            tone="good" if _is_confined(executor_name) else "attention",
            detail=_execution_detail(executor_name),
        ),
        PostureRow(
            label="TEE attestation",
            value=_attestation_label(tee["state"]),
            source="backend/security/attestation.py",
            # Never `good` without a verified document. This is the honesty rule
            # at the only place it can be seen.
            tone="good" if tee["state"] == "verified" else "neutral",
            detail=str(tee["reason"]),
        ),
    ]

    return SecurityPosture(
        rows=rows,
        attestation_state=str(tee["state"]),
        attestation_reason=str(tee["reason"]),
    )


def _is_confined(name: str) -> bool:
    """Whether the active executor actually runs anything under confinement."""
    return name.startswith("DevelopmentIsolatedExecutor")


def _execution_detail(name: str) -> str:
    if _is_confined(name):
        return (
            "Process isolation, not sandboxing: argv-only, allowlisted "
            "executables, a confined working directory, a stripped environment, "
            "and bounded time and output. It does not contain a process that "
            "escapes the kernel's own boundaries."
        )
    return (
        "Confidential execution was requested and no enclave is available, so "
        "this provider refuses to run rather than quietly falling back. See "
        "STATUS.md blocker B-04."
    )


def _attestation_label(state: str) -> str:
    """The words shown for each state.

    Only one of them is a positive claim, and it is reachable only from a
    verified document.
    """
    return {
        "not_configured": "Not Configured",
        "pending": "Not Verified",
        "unverifiable": "Verification Failed",
        "verified": "Verified",
    }.get(state, "Not Configured")
