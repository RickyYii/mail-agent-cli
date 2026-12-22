"""Fork hardening: outgoing attachments come only from one user-visible folder."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from mcp_email_server.application import mutations as mutations_module
from mcp_email_server.outbound_attachments import (
    OUTBOUND_ATTACHMENT_DIR_ENV,
    OutboundAttachmentPolicyError,
    default_outbound_attachment_root,
    outbound_attachment_root,
    resolve_outbound_attachment,
)


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "AI邮件附件"
    root.mkdir()
    monkeypatch.setenv(OUTBOUND_ATTACHMENT_DIR_ENV, str(root))
    return root


def test_default_folder_is_documents_subfolder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(OUTBOUND_ATTACHMENT_DIR_ENV, raising=False)
    assert outbound_attachment_root() == Path(os.path.abspath(default_outbound_attachment_root()))
    assert default_outbound_attachment_root().parent.name == "Documents"


@pytest.mark.parametrize("value", ["off", "OFF", "", "  none  ", "disabled"])
def test_folder_can_be_disabled(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv(OUTBOUND_ATTACHMENT_DIR_ENV, value)
    assert outbound_attachment_root() is None
    with pytest.raises(OutboundAttachmentPolicyError, match="disabled"):
        resolve_outbound_attachment("report.pdf")


def test_file_inside_folder_is_accepted_by_absolute_path_and_bare_name(folder: Path) -> None:
    report = folder / "报价单.xlsx"
    report.write_bytes(b"data")
    assert resolve_outbound_attachment(str(report)) == report.resolve()
    assert resolve_outbound_attachment("报价单.xlsx") == report.resolve()


def test_file_in_subfolder_is_accepted(folder: Path) -> None:
    nested = folder / "客户" / "a.txt"
    nested.parent.mkdir()
    nested.write_text("x", encoding="utf-8")
    assert resolve_outbound_attachment(str(nested)) == nested.resolve()


def test_file_outside_folder_is_refused_without_touching_it(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = folder.parent / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    touched: list[str] = []
    real_stat = os.stat

    def recording_stat(path: object, *args: object, **kwargs: object) -> os.stat_result:
        touched.append(os.fspath(path))  # type: ignore[arg-type]
        return real_stat(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "stat", recording_stat)
    with pytest.raises(OutboundAttachmentPolicyError, match="outgoing attachment folder"):
        resolve_outbound_attachment(str(outside))
    assert not any("secret.txt" in item for item in touched)


@pytest.mark.parametrize(
    "raw",
    [
        "../secret.txt",
        "sub/../../secret.txt",
        pytest.param("..\\secret.txt", marks=pytest.mark.skipif(os.name != "nt", reason="Windows separator")),
    ],
)
def test_traversal_out_of_folder_is_refused(folder: Path, raw: str) -> None:
    (folder.parent / "secret.txt").write_text("secret", encoding="utf-8")
    with pytest.raises(OutboundAttachmentPolicyError):
        resolve_outbound_attachment(raw)


def test_folder_itself_is_not_an_attachment(folder: Path) -> None:
    with pytest.raises(OutboundAttachmentPolicyError):
        resolve_outbound_attachment(str(folder))


@pytest.mark.parametrize("raw", ["\\\\fileserver\\share\\a.txt", "//fileserver/share/a.txt"])
def test_network_paths_are_refused(folder: Path, raw: str) -> None:
    with pytest.raises(OutboundAttachmentPolicyError, match="Network"):
        resolve_outbound_attachment(raw)


def test_missing_file_inside_folder_is_not_found(folder: Path) -> None:
    with pytest.raises(FileNotFoundError):
        resolve_outbound_attachment("missing.pdf")


def test_directory_inside_folder_is_not_a_file(folder: Path) -> None:
    (folder / "sub").mkdir()
    with pytest.raises(ValueError, match="not a file"):
        resolve_outbound_attachment("sub")


def test_missing_folder_explains_what_to_do(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(OUTBOUND_ATTACHMENT_DIR_ENV, str(tmp_path / "not-created"))
    with pytest.raises(OutboundAttachmentPolicyError, match="does not exist yet"):
        resolve_outbound_attachment("a.txt")


def test_link_inside_folder_pointing_outside_is_refused(folder: Path) -> None:
    outside = folder.parent / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    link = folder / "innocent.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("creating symbolic links is not permitted here")
    with pytest.raises(OutboundAttachmentPolicyError, match="outside"):
        resolve_outbound_attachment("innocent.txt")


@pytest.mark.skipif(os.name != "nt", reason="Windows paths compare case-insensitively")
def test_windows_case_differences_stay_inside(folder: Path) -> None:
    report = folder / "Report.PDF"
    report.write_bytes(b"x")
    assert resolve_outbound_attachment(str(report).upper()).name.casefold() == "report.pdf"


def test_application_preflight_refuses_before_any_provider_effect(folder: Path) -> None:
    outside = folder.parent / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    with pytest.raises(OutboundAttachmentPolicyError):
        mutations_module._preflight_attachment_sizes((str(outside),))
    inside = folder / "ok.txt"
    inside.write_text("ok", encoding="utf-8")
    mutations_module._preflight_attachment_sizes((str(inside), "ok.txt"))
