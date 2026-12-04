from __future__ import annotations

import pytest

from arango_byoc_deploy.cli import build_parser, main


def test_update_is_an_alias_for_release() -> None:
    """The estate's copies used both names; migrating should not break habits."""
    parser = build_parser()

    release = parser.parse_args(["release"])
    update = parser.parse_args(["update"])

    assert release.func is update.func


def test_rollback_requires_a_target() -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["rollback"])


def test_tool_version_and_release_version_do_not_collide(capsys: pytest.CaptureFixture[str]) -> None:
    """`--version` on the tool prints it; `release --version X` sets the release."""
    args = build_parser().parse_args(["release", "--version", "1.2.3"])
    assert args.version == "1.2.3"

    with pytest.raises(SystemExit):
        build_parser().parse_args(["--version"])
    assert "arango-byoc-deploy" in capsys.readouterr().out


def test_missing_configuration_is_a_clean_error_not_a_traceback(
    tmp_path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(["--repo", str(tmp_path), "list"])

    assert code == 1
    assert "no BYOC configuration" in capsys.readouterr().err


# -- release number sources ----------------------------------------------------


from pathlib import Path  # noqa: E402

from arango_byoc_deploy.cli import release_version  # noqa: E402
from arango_byoc_deploy.config import AppConfig, VersionSource  # noqa: E402
from arango_byoc_deploy.platform import DeployError  # noqa: E402


def _cfg(source: VersionSource | None = None) -> AppConfig:
    return AppConfig(app_name="a", instance="a", version_source=source)


def test_release_defaults_to_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "a"\nversion = "1.4.0"\n')

    assert release_version(tmp_path, _cfg(), None) == "1.4.0"


def test_release_from_a_json_file(tmp_path: Path) -> None:
    """worldview is Node.js: its release lives in package.json."""
    (tmp_path / "package.json").write_text('{"name": "w", "version": "2.1.0"}')

    assert (
        release_version(tmp_path, _cfg(VersionSource(file="package.json", json_key="version")), None)
        == "2.1.0"
    )


def test_release_from_a_regex(tmp_path: Path) -> None:
    """sparql-py keeps its release in __init__.py, not pyproject."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text('__version__ = "0.3.1"\n')
    source = VersionSource(file="pkg/__init__.py", regex=r'^__version__ = "([^"]+)"')

    assert release_version(tmp_path, _cfg(source), None) == "0.3.1"


def test_an_explicit_version_wins(tmp_path: Path) -> None:
    assert release_version(tmp_path, _cfg(), "9.9.9") == "9.9.9"


def test_a_missing_version_source_is_a_clear_error(tmp_path: Path) -> None:
    with pytest.raises(DeployError, match="not found"):
        release_version(tmp_path, _cfg(VersionSource(file="nope.json", json_key="version")), None)


def test_upload_is_a_command() -> None:
    args = build_parser().parse_args(["upload", "--version", "1.0", "--exact"])

    assert args.func.__name__ == "cmd_upload"
    assert (args.version, args.exact) == ("1.0", True)


def test_verify_accepts_an_expected_version() -> None:
    assert build_parser().parse_args(["verify", "--expect-version", "1.0"]).expect_version == "1.0"


def test_no_ui_drops_the_ui_from_preflight_and_verify() -> None:
    from arango_byoc_deploy.cli import without_ui

    cfg = AppConfig(
        app_name="a",
        instance="a",
        required_members=("entrypoint", "ui/dist/index.html"),
        index_html="ui/dist/index.html",
    )

    bare = without_ui(cfg)

    assert (bare.has_ui, bare.index_html, bare.required_members) == (False, None, ("entrypoint",))
    assert bare.effective_ready_path == "/health"
    assert build_parser().parse_args(["--no-ui", "release"]).no_ui is True


def test_release_from_the_bundles_filename(tmp_path: Path) -> None:
    """FinReflectKG / gdelt: the artifact being deployed is the authority."""
    source = VersionSource(tarball_regex=r"finreflectkg-timetravel-(.+)\.tar\.gz")
    bundle = tmp_path / "finreflectkg-timetravel-1.0.3.tar.gz"

    assert release_version(tmp_path, _cfg(source), None, bundle) == "1.0.3"
    with pytest.raises(DeployError, match="cannot read a version"):
        release_version(tmp_path, _cfg(source), None, tmp_path / "other.tar.gz")


def test_preflight_needs_no_cluster_credentials(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """It inspects a local bundle; CI and package-script tests have no .env."""
    import io
    import tarfile

    (tmp_path / "arango-byoc.toml").write_text('app-name = "a"\ninstance = "a"\ndatabase = "db1"\n')
    bundle = tmp_path / "b.tar.gz"
    with tarfile.open(bundle, "w:gz") as archive:
        data = b"entrypoint = __file__\n"
        info = tarfile.TarInfo("./entrypoint")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))

    code = main(["--repo", str(tmp_path), "preflight", "--tarball", str(bundle)])

    assert code == 0, capsys.readouterr().err
    assert "pre-flight OK" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("build", "release"),
    [
        ("3.0.0-4", "3.0.0"),
        ("1.2.0-rc1-2", "1.2.0-rc1"),
        ("0.5.2", None),
        # A suffix that is not a build number is not a build number. Without
        # these, `tail.isdigit()` could be dropped and only the happy path would
        # notice — "1.0.0-rc" would resolve to the release "1.0.0" and a
        # rollback would then demand a version the build never reports.
        ("1.0.0-rc", None),
        ("3.0.0-", None),
    ],
)
def test_release_of_a_build(build: str, release: str | None) -> None:
    """A rollback verifies the target's release; a plain-version build cannot be checked."""
    from arango_byoc_deploy.cli import release_of

    assert release_of(build) == release


def test_rollback_to_a_modern_build_expects_its_release(tmp_path: Path, monkeypatch) -> None:
    """The regression: expect_version was None for every target, so a rollback
    to a modern build was never checked against the version it claims to be.

    The legacy half is covered by test_a_legacy_rollback_that_serves_exits_unverified;
    this is the other half, and it is the one that silently passed.
    """
    from arango_byoc_deploy import cli

    (tmp_path / "arango-byoc.toml").write_text(
        'app-name = "a"\ninstance = "inst"\ndatabase = "db1"\nhas-ui = false\n'
        'version-probe = { path = "/healthz", json-key = "version" }\n'
    )
    (tmp_path / ".env").write_text("ARANGO_URL=https://cluster.example\nARANGO_USER=u\nARANGO_PASSWORD=p\n")

    monkeypatch.setattr(
        cli._Context, "platform", property(lambda self: _PackageListing(["0.5.2", "3.0.0-1"]))
    )
    seen: dict[str, object] = {}

    def fake_swap(ctx, args, version, expect_version=None, *, unverifiable=False):
        seen.update(version=version, expect_version=expect_version, unverifiable=unverifiable)
        return 0

    monkeypatch.setattr(cli, "_swap", fake_swap)

    args = cli.build_parser().parse_args(["--repo", str(tmp_path), "rollback", "--to", "3.0.0-1"])
    assert cli.cmd_rollback(args) == 0
    assert seen == {"version": "3.0.0-1", "expect_version": "3.0.0", "unverifiable": False}


class _PackageListing:
    """Just enough platform for cmd_rollback's availability check."""

    def __init__(self, versions: list[str]) -> None:
        self._versions = versions

    def list_packages(self, _app_name: str) -> list[dict[str, str]]:
        return [{"name": "a", "version": v} for v in self._versions]


def test_a_legacy_rollback_that_serves_exits_unverified(tmp_path: Path) -> None:
    """NFR-22 (agentic-graph-analytics): serving is not proof of which build is live."""
    # test_platform_and_verify is imported by bare module name, not as
    # `tests.test_platform_and_verify`: pytest puts tests/ on sys.path (it has no
    # __init__.py), but the repo root is only there under `python -m pytest`,
    # which adds the cwd. CI runs the console script, where `tests` is not a
    # module at all — which is how this passed locally and failed in CI.
    from test_platform_and_verify import FakeSession, _response

    from arango_byoc_deploy import cli

    (tmp_path / "arango-byoc.toml").write_text(
        'app-name = "a"\ninstance = "inst"\ndatabase = "AIM"\nhas-ui = false\n'
        'version-probe = { path = "/healthz", json-key = "version" }\n'
    )
    (tmp_path / ".env").write_text("ARANGO_URL=https://cluster.example\nARANGO_USER=u\nARANGO_PASSWORD=p\n")
    args = cli.build_parser().parse_args(["--repo", str(tmp_path), "verify"])
    ctx = cli._Context(args)
    fake = FakeSession()
    fake.route("POST", "/_open/auth", _response(200, {"jwt": "t"}))
    fake.route("GET", "/inst/health", _response(200, {"status": "ok"}))
    # A legacy build has no /healthz: probing it would 404 and misreport FAILED.
    fake.route("GET", "/inst/healthz", _response(404, text="<html>Not Found</html>"))
    ctx.platform.session = fake  # type: ignore[assignment]

    code = cli._verify(ctx, args, None, unverifiable=True)

    assert code == cli.EXIT_UNVERIFIED


# `verify` proves the right build is live, not merely that something is.
#
# agentic-graph-analytics, 2026-11-19: a standalone `verify` printed
# "[ -- ] live version 3.1.0 => VERIFIED" against a build five weeks old,
# because with no expected version it had nothing to fail on. The version was
# only ever checked by `release`/`update`, which pass one.


def _verify_args(**overrides):
    argv = ["verify"] + [
        a for k, v in overrides.items() for a in (f"--{k.replace('_', '-')}", v) if v is not True
    ]
    if overrides.get("any_version") is True:
        argv = ["verify", "--any-version"]
    return build_parser().parse_args(argv)


def _capture_expected(monkeypatch, *, repo_release):
    from arango_byoc_deploy import cli

    seen: dict[str, object] = {}
    monkeypatch.setattr(cli, "_Context", lambda args: object())
    monkeypatch.setattr(cli, "_release_or_none", lambda ctx, explicit, tarball=None: repo_release)
    monkeypatch.setattr(
        cli, "_verify", lambda ctx, args, expected=None, **kw: seen.setdefault("expected", expected) or 0
    )
    return seen


def test_verify_defaults_to_the_repository_release(monkeypatch) -> None:
    from arango_byoc_deploy.cli import cmd_verify

    seen = _capture_expected(monkeypatch, repo_release="3.1.0")

    cmd_verify(_verify_args())

    assert seen["expected"] == "3.1.0"


def test_any_version_restores_the_informational_behaviour(monkeypatch) -> None:
    from arango_byoc_deploy.cli import cmd_verify

    seen = _capture_expected(monkeypatch, repo_release="3.1.0")

    cmd_verify(_verify_args(any_version=True))

    assert seen["expected"] is None


def test_an_explicit_expected_version_still_wins(monkeypatch) -> None:
    from arango_byoc_deploy.cli import cmd_verify

    seen = _capture_expected(monkeypatch, repo_release="3.1.0")

    cmd_verify(_verify_args(expect_version="2.0.0"))

    assert seen["expected"] == "2.0.0"


def test_verify_still_runs_where_the_repository_has_no_release(monkeypatch) -> None:
    from arango_byoc_deploy.cli import cmd_verify

    seen = _capture_expected(monkeypatch, repo_release=None)

    cmd_verify(_verify_args())

    assert seen["expected"] is None
