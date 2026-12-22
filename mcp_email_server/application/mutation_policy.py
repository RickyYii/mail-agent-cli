"""Stable, explicit mail mutation grants (never infer future grants)."""

from collections.abc import Sequence
from typing import Literal, cast

MutationClass = Literal["draft", "organize", "delete", "send", "append"]
DEFAULT_ALLOWED_MUTATIONS: tuple[MutationClass, ...] = ("draft", "organize", "delete", "send", "append")
# A brand-new managed catalog starts read + draft only: the user reviews and
# sends drafts themselves until they deliberately widen the grants in the UI.
# Existing catalogs and legacy settings keep the upstream default above.
INITIAL_CATALOG_MUTATIONS: tuple[MutationClass, ...] = ("draft",)
# Drafts are only saved, never sent, so they may be addressed to anyone. The
# recipient list must be narrowed when "send" is granted; the simplified UI
# replaces it with the person's own mail domain in that case.
INITIAL_CATALOG_RECIPIENTS: tuple[str, ...] = ("*",)


def validate_mutations(values: Sequence[str]) -> None:
    if len(values) != len(set(values)) or any(value not in DEFAULT_ALLOWED_MUTATIONS for value in values):
        raise ValueError("allowed_mutations must contain unique draft/organize/delete/send/append grants")


def require_mutation(values: tuple[MutationClass, ...], grant: MutationClass) -> None:
    if grant not in values:
        raise PermissionError(f"Mutation class '{grant}' is not allowed for this account")


def require_append_permissions(values: tuple[MutationClass, ...], flags: Sequence[str] | None) -> None:
    """Authorize general APPEND without narrowing historical full-grant flags."""
    require_mutation(values, "append")
    if flags is not None and any(flag.casefold() == r"\deleted" for flag in flags):
        require_mutation(values, "delete")


def parse_mutations(values: Sequence[str]) -> tuple[MutationClass, ...]:
    validate_mutations(values)
    return cast(tuple[MutationClass, ...], tuple(values))
