"""C9-03: what Continuity is allowed to claim about hardware-backed execution.

`03_SECURITY_ACCESS.md` §7 states the rule: Continuity never displays an
attested state unless real hardware-backed attestation has actually been
performed and verified. This module is that rule expressed as code, so it is
enforced by a test rather than by everyone remembering.

The shape of the honesty is in the types. There is no boolean anywhere saying
"attested". There is an `AttestationState`, and the only member that means
anything positive is `VERIFIED` — which `attestation_state()` can return **only**
when handed an `AttestationDocument` that passed `verify()`. There is no
argument, setting, or environment variable that produces it, which is what
`tests/security/test_attestation_honesty.py` asserts over this module's public
surface.

**Nothing here can currently produce a verified document, and that is the
truthful answer rather than a gap.** Attestation on AWS Nitro Enclaves means a
COSE_Sign1 document signed by the Nitro Hypervisor, carrying PCR measurements of
the enclave image, validated against the AWS Nitro Enclaves root certificate —
and obtaining one requires running inside an enclave on enclave-capable
hardware. `STATUS.md` blocker B-04 records the exact setup that would be needed.
Until that exists, `attestation_state()` returns `NOT_CONFIGURED`, and every
surface that displays it says exactly that.

The verification below is deliberately incomplete in one specific way, and it
matters: it checks a document's *structure and freshness*, and it does **not**
verify a Nitro signature chain, because implementing a signature check with no
enclave to produce a real signature would be writing a verifier that has never
verified anything. `verify()` therefore refuses every document it is given
unless a real verifier has been installed, and says so.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any, Final, Protocol, runtime_checkable

from backend.observability.logging import get_logger

logger = get_logger(__name__)

#: How old a document may be and still mean anything. An attestation is a claim
#: about a machine's state at a moment; an old one is a claim about the past.
MAX_DOCUMENT_AGE: Final = timedelta(minutes=5)

#: Platform Configuration Registers a Nitro attestation document carries. PCR0
#: measures the enclave image, PCR1 the kernel and boot ramdisk, PCR2 the
#: application. A KMS key policy pins `kms:RecipientAttestation:PCR0` to decide
#: which enclave image may decrypt — which is the whole point of the mechanism.
EXPECTED_PCRS: Final = frozenset({"PCR0", "PCR1", "PCR2"})


class AttestationState(StrEnum):
    """What Continuity may say about hardware-backed execution.

    Four states, and only one of them is a positive claim. `UNVERIFIABLE` exists
    so a document that arrived and failed is distinguishable from no document at
    all — "we checked and it did not hold up" and "there is nothing here" are
    different facts, and collapsing them would hide a failing enclave.
    """

    #: No enclave, no document. The honest default, and the current reality.
    NOT_CONFIGURED = "not_configured"
    #: A document exists and has not been verified. Never displayed as attested.
    PENDING = "pending"
    #: A document was checked and did not hold up.
    UNVERIFIABLE = "unverifiable"
    #: A document was verified by a real verifier. The only positive claim.
    VERIFIED = "verified"


class AttestationUnavailable(Exception):
    """No attestation can be produced on this machine.

    Raised rather than returning a default, because every caller of `attest()`
    is asking a question whose wrong answer is a false security claim.
    """


@dataclass(frozen=True, slots=True)
class AttestationDocument:
    """A raw attestation document and the measurements it carries.

    Deliberately dumb: it holds bytes and parsed fields and makes no claim about
    whether any of it is genuine. Only `verify()` decides that, and only a real
    verifier can make it succeed.
    """

    #: The COSE_Sign1 document exactly as the hypervisor produced it.
    raw: bytes
    #: Measurement register → hex digest.
    pcrs: dict[str, str] = field(default_factory=dict)
    issued_at: datetime | None = None
    module_id: str = ""
    #: Where the document came from, for the audit trail.
    source: str = ""

    @property
    def digest(self) -> str:
        """A stable identity for this document."""
        return hashlib.sha256(self.raw).hexdigest()

    def age(self, *, now: datetime | None = None) -> timedelta | None:
        if self.issued_at is None:
            return None
        return (now or datetime.now(UTC)) - self.issued_at

    def summary(self) -> dict[str, Any]:
        """Safe to display. Measurements are public values, not secrets."""
        return {
            "module_id": self.module_id,
            "digest": self.digest,
            "pcrs": dict(sorted(self.pcrs.items())),
            "issued_at": self.issued_at.isoformat() if self.issued_at else None,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class VerificationResult:
    """Whether a document held up, and why not when it did not."""

    state: AttestationState
    reason: str
    document: AttestationDocument | None = None

    @property
    def verified(self) -> bool:
        """True only for `VERIFIED`. The one place this word is decided."""
        return self.state is AttestationState.VERIFIED

    def summary(self) -> dict[str, Any]:
        return {
            "state": self.state.value,
            "reason": self.reason,
            "document": self.document.summary() if self.document else None,
        }


@runtime_checkable
class AttestationVerifier(Protocol):
    """Something that can decide whether a document is genuine.

    A protocol with no implementation in this repository, on purpose. A verifier
    must check the COSE_Sign1 signature against the AWS Nitro Enclaves root
    certificate and validate the certificate chain — and one written without an
    enclave to produce a real document would be a verifier that has never
    verified anything, tested only against inputs its author invented. That is
    how a security control becomes decorative.
    """

    def verify(self, document: AttestationDocument) -> VerificationResult: ...


#: The installed verifier. `None` is the current and honest state.
_verifier: AttestationVerifier | None = None


def install_verifier(verifier: AttestationVerifier | None) -> None:
    """Install the verifier that decides whether documents are genuine.

    Exists so a deployment that really runs in an enclave can supply one without
    this module having to guess at an implementation. It changes nothing about
    what may be *claimed*: a verifier that returns `VERIFIED` for a document is
    still the only way to reach that state, and it has to have been given a
    document to do it.
    """
    global _verifier
    _verifier = verifier
    logger.info(
        "continuity.attestation_verifier",
        extra={"installed": verifier is not None},
    )


def verify(document: AttestationDocument | None) -> VerificationResult:
    """Decide what may be claimed about this document.

    Fails closed at every step. No document, no verifier, a malformed document,
    a stale one, or a verifier that declines — all of them produce a state that
    is not `VERIFIED`, with the reason recorded.
    """
    if document is None:
        return VerificationResult(
            state=AttestationState.NOT_CONFIGURED,
            reason="no attestation document was produced on this machine",
        )

    if _verifier is None:
        # The current reality, and the reason it is not an error: a deployment
        # without an enclave is a valid deployment. It simply may not claim one.
        return VerificationResult(
            state=AttestationState.PENDING,
            reason=(
                "a document exists and no verifier is installed, so nothing "
                "has been verified"
            ),
            document=document,
        )

    missing = EXPECTED_PCRS - set(document.pcrs)
    if missing:
        return VerificationResult(
            state=AttestationState.UNVERIFIABLE,
            reason=f"the document is missing measurements: {sorted(missing)}",
            document=document,
        )

    if _debug_measurements(document):
        # An enclave booted with `--debug-mode` or `--attach-console` produces
        # an attestation document whose PCRs are entirely zeroes. AWS states
        # plainly that such a document cannot be used for cryptographic
        # attestation — it proves the enclave was running in a mode where its
        # contents are inspectable, which is the opposite of what attesting is
        # for. Rejected here rather than left to a verifier to remember.
        return VerificationResult(
            state=AttestationState.UNVERIFIABLE,
            reason=(
                "the measurements are all zeroes, which is what a debug-mode "
                "enclave produces; it cannot be used for attestation"
            ),
            document=document,
        )

    age = document.age()
    if age is None:
        return VerificationResult(
            state=AttestationState.UNVERIFIABLE,
            reason="the document carries no issue time, so it cannot be fresh",
            document=document,
        )
    if age > MAX_DOCUMENT_AGE:
        return VerificationResult(
            state=AttestationState.UNVERIFIABLE,
            reason=f"the document is {int(age.total_seconds())}s old",
            document=document,
        )

    result = _verifier.verify(document)
    if result.verified:
        logger.info("continuity.attestation_verified", extra=document.summary())
    else:
        logger.warning("continuity.attestation_rejected", extra=result.summary())
    return result


def _debug_measurements(document: AttestationDocument) -> bool:
    """Whether every measurement is zero, as a debug-mode enclave emits."""
    return bool(document.pcrs) and all(
        set(value) <= {"0"} for value in document.pcrs.values()
    )


def attestation_state(document: AttestationDocument | None = None) -> AttestationState:
    """The state Continuity may display.

    The only route to `VERIFIED` in the codebase, and it runs through `verify()`.
    There is no parameter, setting, or environment variable that reaches it —
    only a real document that a real verifier accepted.
    """
    return verify(document).state


def describe() -> dict[str, Any]:
    """What the security page shows, with nothing inferred.

    Called with no document because none exists: producing one requires running
    inside an enclave. When that changes, the caller passes the document it
    obtained and this says what was actually established.
    """
    result = verify(None)
    return {
        "state": result.state.value,
        "reason": result.reason,
        "verifier_installed": _verifier is not None,
        "document": None,
    }
