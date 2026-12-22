"""Check GitHub for a newer Modan2 release, download it and install it.

The main window asks this module whether a newer version has been published:
shortly after launch (at most once a day, and only if the preference is on) and
whenever the About box is opened. If the user accepts, :func:`prepare_update`
downloads and verifies the new version while Modan2 is still running, and
:func:`install` puts it in place once Modan2 has closed.

Which releases count as "newer":

* A **stable** release counts whenever it is higher than the running version.
* A **pre-release** counts only on the running version's own line -- same
  major.minor.patch -- and only when the running version is itself a
  pre-release. Someone on 0.2.0-beta.5 is offered 0.2.0-beta.6, 0.2.0-rc.1 and
  0.2.0, but not 0.3.0-alpha.1: an alpha of the next version is a test build,
  not an update. Someone on a stable version is offered stable versions only.

GitHub's ``/releases/latest`` cannot be used: it skips pre-releases, and every
0.2.0 build so far is one. The full list is fetched and filtered here instead.

What "install" means depends on how this copy of Modan2 was installed, which
:func:`install_method` works out:

* **Windows, from the installer** -- run the new installer silently. It reuses
  the installation folder and starts the new version when it is done.
* **Linux AppImage** -- replace the file with the new one and start it, having
  first tried out that the new one starts on this computer at all.
* **macOS** -- open the downloaded disk image. The application is neither signed
  nor notarized, so replacing it is left to the user.
* **Anything else** (a source checkout, an unpacked copy, a folder that cannot
  be written) -- nothing is installed; the download page is linked instead.

**A download is installed only if its SHA-256 matches the one GitHub publishes
for that release.** This proves the file is the one on the release page. It does
not prove who put it there: releases are not signed.

No network access happens on import; only :func:`fetch_releases` and
:func:`prepare_update` contact GitHub.
"""

import contextlib
import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

import semver

logger = logging.getLogger(__name__)

RELEASES_API_URL = "https://api.github.com/repos/jikhanjung/Modan2/releases"
RELEASES_PAGE_URL = "https://github.com/jikhanjung/Modan2/releases"
DOWNLOAD_URL_PREFIX = "https://github.com/jikhanjung/Modan2/releases/download/"
REQUEST_TIMEOUT = 10  # seconds
DOWNLOAD_TIMEOUT = 30  # seconds without receiving anything
CHUNK_SIZE = 256 * 1024
TRIAL_TIMEOUT = 120  # seconds for a new AppImage to start and exit again
CHECK_INTERVAL = datetime.timedelta(days=1)

WINDOWS_INSTALLER = "windows-installer"
APPIMAGE = "appimage"
DISK_IMAGE = "disk-image"

# /SILENT shows the installer's progress window but asks nothing. The installer's
# [Run] entry has no "skipifsilent" flag, so it starts the new version itself.
#
# /NOCLOSEAPPLICATIONS because a silent Inno Setup otherwise closes every program
# that uses the files, without asking: a second Modan2 window would go, and any
# unsaved edits with it. With it, Setup retries a file in use for a few seconds
# (which covers this process still exiting) and then asks. That question is why
# /SUPPRESSMSGBOXES is not here.
WINDOWS_INSTALLER_ARGS = ("/SILENT", "/NOCLOSEAPPLICATIONS", "/NORESTART")

WORK_DIR_PREFIX = "modan2-update-"
PREVIOUS_SUFFIX = ".previous"


class UpdateError(Exception):
    """The update could not be downloaded, verified or installed."""


class UpdateCancelled(Exception):  # noqa: N818 - not an error: the user asked for it
    """The user cancelled the download."""


@dataclass
class PreparedUpdate:
    """A downloaded and verified update, ready for :func:`install`."""

    method: str
    path: str  # the installer, the new AppImage, or the disk image
    work_dir: str | None = None  # removed when the update is discarded
    target: str | None = None  # AppImage: the file to replace


def parse_version(text):
    """A ``semver.Version`` from ``"v0.2.0-beta.5"`` or ``"0.2.0-beta.5"``,
    or ``None`` when the text is not a semantic version."""
    if not text:
        return None
    try:
        return semver.Version.parse(text[1:] if text[:1] in ("v", "V") else text)
    except (ValueError, TypeError):
        return None


def is_offered(candidate, current):
    """Whether release version ``candidate`` should be offered to someone
    running ``current`` (see the module docstring for the rule)."""
    if candidate <= current:
        return False
    if candidate.prerelease is None:
        return True
    same_line = (candidate.major, candidate.minor, candidate.patch) == (current.major, current.minor, current.patch)
    return same_line and current.prerelease is not None


def platform_asset(assets, platform=None):
    """The download for ``platform`` (``sys.platform`` by default) among a
    release's assets, as GitHub describes it, or ``None`` if it has none.

    Matches the names the release workflow publishes:
    ``Modan2-Windows-Installer-*.zip``, ``Modan2-macOS-Installer-*.dmg`` and
    ``Modan2-Linux-*.AppImage``.
    """
    platform = platform or sys.platform
    if platform.startswith("win"):
        wanted = [
            lambda n: "Windows-Installer" in n and n.endswith(".zip"),
            lambda n: "Windows" in n and n.endswith(".zip"),
        ]
    elif platform == "darwin":
        wanted = [lambda n: n.endswith(".dmg")]
    else:
        wanted = [lambda n: n.endswith(".AppImage")]
    for match in wanted:
        for asset in assets or []:
            name = asset.get("name", "")
            if match(name) and asset.get("browser_download_url"):
                return asset
    return None


def _published_sha256(asset):
    """The SHA-256 GitHub computed for an asset, or ``None`` (older uploads)."""
    match = re.fullmatch(r"sha256:([0-9a-fA-F]{64})", str((asset or {}).get("digest") or ""))
    return match.group(1).lower() if match else None


def find_update(current_version, releases, platform=None):
    """The newest release offered to ``current_version``, or ``None``.

    Args:
        current_version: the running version string.
        releases: GitHub's release list (dicts with ``tag_name``, ``draft``,
            ``html_url`` and ``assets``).
        platform: ``sys.platform`` value to pick the download for.

    Returns:
        ``{"version", "tag", "page_url", "asset_name", "asset_url",
        "asset_size", "asset_sha256", "checksums_url"}`` -- ``asset_*`` are
        ``None`` when the release has no file for this platform, in which case
        the release page is the link to give. ``None`` when nothing newer is
        offered or the running version cannot be parsed.
    """
    current = parse_version(current_version)
    if current is None:
        return None
    best = None
    for release in releases or []:
        if release.get("draft"):
            continue
        version = parse_version(release.get("tag_name", ""))
        if version is None or not is_offered(version, current):
            continue
        if best is None or version > best[0]:
            best = (version, release)
    if best is None:
        return None
    version, release = best
    asset = platform_asset(release.get("assets"), platform) or {}
    checksums = next((a for a in release.get("assets") or [] if a.get("name") == "SHA256SUMS.txt"), {})
    return {
        "version": str(version),
        "tag": release.get("tag_name"),
        "page_url": release.get("html_url") or RELEASES_PAGE_URL,
        "asset_name": asset.get("name"),
        "asset_url": asset.get("browser_download_url"),
        "asset_size": asset.get("size"),
        "asset_sha256": _published_sha256(asset),
        "checksums_url": checksums.get("browser_download_url"),
    }


def _ssl_contexts():
    """TLS contexts to try, in order. Every one verifies certificates.

    1. **The operating system's own trust store** (``truststore``): the Windows
       certificate store, the macOS keychain, the distribution's CA files on
       Linux. This is the one that works on a network that inspects TLS -- an
       institute or company proxy that re-signs traffic with its own root
       certificate. IT installs that root in the OS store, where browsers find
       it; a bundled CA list cannot know about it.
    2. **certifi's bundled CA list**: for a frozen build whose OpenSSL cannot
       find the system certificates (PyInstaller on macOS, an AppImage on an
       unusual Linux layout) and has no native store to ask.
    3. Python's default context, if neither package is available.
    """
    contexts = []
    try:
        import truststore

        contexts.append(truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    except ImportError:
        logger.debug("truststore not installed; the OS trust store is not consulted")
    try:
        import certifi

        contexts.append(ssl.create_default_context(cafile=certifi.where()))
    except ImportError:
        logger.debug("certifi not installed; no bundled CA list to fall back on")
    return contexts or [ssl.create_default_context()]


def _is_certificate_failure(error):
    reason = getattr(error, "reason", error)
    return isinstance(reason, ssl.SSLCertVerificationError)


def _open_url(url, timeout, accept="*/*"):
    """Open a GitHub URL, trying each context of :func:`_ssl_contexts` in turn.

    Moves on only when the certificate could not be verified; any other failure
    (no network, a timeout, an HTTP error) is final. A proxy configured in the
    environment (``HTTPS_PROXY``) or, on Windows, in the system settings is used
    as urllib finds it.
    """
    from MdUtils import PROGRAM_NAME, PROGRAM_VERSION

    # S310: every caller passes a fixed https constant or a URL checked by
    # _require_release_url, never user input.
    request = urllib.request.Request(  # noqa: S310
        url, headers={"Accept": accept, "User-Agent": f"{PROGRAM_NAME}/{PROGRAM_VERSION}"}
    )
    *fallbacks, last = _ssl_contexts()
    for i, context in enumerate(fallbacks, start=1):
        try:
            return urllib.request.urlopen(request, timeout=timeout, context=context)  # noqa: S310
        except OSError as e:
            if not _is_certificate_failure(e):
                raise
            logger.info("Update: certificate not verified with trust source %d, trying the next: %s", i, e)
    return urllib.request.urlopen(request, timeout=timeout, context=last)  # noqa: S310


def fetch_releases(timeout=REQUEST_TIMEOUT):
    """GitHub's release list for Modan2 (newest first, first page).

    Raises:
        OSError: network, TLS or HTTP failure (``urllib.error.URLError`` is one).
        ValueError: the response is not the expected JSON list.
    """
    with _open_url(RELEASES_API_URL, timeout, accept="application/vnd.github+json") as response:
        releases = json.loads(response.read().decode("utf-8"))
    if not isinstance(releases, list):
        raise ValueError("unexpected response from GitHub")
    return releases


def check_for_update(current_version, platform=None):
    """Fetch the releases and return :func:`find_update`'s answer.

    Raises what :func:`fetch_releases` raises; the caller reports it.
    """
    return find_update(current_version, fetch_releases(), platform)


def is_check_due(last_check, now=None):
    """Whether a day has passed since ``last_check`` (ISO text, or empty).

    A date that cannot be read, or lies in the future because the clock was
    changed, counts as due: it must not switch the check off for good.
    """
    now = now or datetime.datetime.now(datetime.UTC)
    try:
        last = datetime.datetime.fromisoformat(last_check)
        return not datetime.timedelta(0) <= now - last < CHECK_INTERVAL
    except (TypeError, ValueError):
        return True


# --- How this copy was installed ----------------------------------------------


def is_packaged():
    """Whether this is a released build rather than a source checkout."""
    return bool(getattr(sys, "frozen", False))


def _running_appimage():
    """The AppImage file this process runs from, or ``None``.

    ``APPIMAGE`` alone is not enough: it is inherited by anything started from
    another AppImage (a terminal, an IDE), and that file is not ours to replace.
    The executable must also live inside that AppImage's own mount.
    """
    appimage, appdir = os.environ.get("APPIMAGE"), os.environ.get("APPDIR")
    if not appimage or not appdir or not os.path.isfile(appimage):
        return None
    if not Path(sys.executable).resolve().is_relative_to(Path(appdir).resolve()):
        return None
    return os.path.realpath(appimage)


def install_method(platform=None):
    """How an update can be installed over this copy, or ``None`` if it cannot
    and the user has to download it (see the module docstring)."""
    if not is_packaged():
        return None
    platform = platform or sys.platform
    if platform.startswith("win"):
        # Inno Setup leaves its uninstaller beside the program; an unpacked copy
        # has none, and updating that one would install a second Modan2.
        folder = Path(sys.executable).parent
        return WINDOWS_INSTALLER if any(folder.glob("unins*.exe")) else None
    if platform == "darwin":
        return DISK_IMAGE
    appimage = _running_appimage()
    if appimage and os.access(os.path.dirname(appimage), os.W_OK):
        return APPIMAGE
    return None


# --- Downloading --------------------------------------------------------------


def _require_release_url(url):
    if not str(url or "").startswith(DOWNLOAD_URL_PREFIX):
        raise UpdateError(f"unexpected download address: {url}")
    return url


def _expected_sha256(info):
    """The checksum the download must have. No checksum, no installation."""
    if info.get("asset_sha256"):
        return info["asset_sha256"]
    if info.get("checksums_url"):
        with _open_url(_require_release_url(info["checksums_url"]), REQUEST_TIMEOUT) as response:
            text = response.read(1024 * 1024).decode("utf-8", errors="replace")
        for line in text.splitlines():
            match = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line.strip())
            if match and match.group(2) == info["asset_name"]:
                return match.group(1).lower()
    raise UpdateError("the release has no checksum for this file, so it cannot be verified")


def download(info, folder, progress=None, cancelled=None):
    """Download the release's file into ``folder``, verify it, return its path.

    ``progress`` is called as ``(received, total)`` in bytes, ``total`` being 0
    when unknown. ``cancelled`` is polled, and stops the download when true. The
    file gets its final name only after its checksum has matched.

    Raises:
        UpdateError: the file failed verification, or cannot be trusted.
        UpdateCancelled: ``cancelled`` returned true.
        OSError: network or disk failure.
    """
    url = _require_release_url(info["asset_url"])
    name = info["asset_name"] or ""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", name):
        raise UpdateError(f"unexpected file name: {name!r}")
    expected = _expected_sha256(info)

    final = os.path.join(folder, name)
    partial = final + ".part"
    digest = hashlib.sha256()
    received = 0
    try:
        with _open_url(url, DOWNLOAD_TIMEOUT) as response, open(partial, "wb") as out:
            total = int(info.get("asset_size") or response.headers.get("Content-Length") or 0)
            while True:
                if cancelled is not None and cancelled():
                    raise UpdateCancelled
                chunk = response.read(CHUNK_SIZE)
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                received += len(chunk)
                if progress is not None:
                    progress(received, total)
        if digest.hexdigest() != expected:
            raise UpdateError("the downloaded file does not match the checksum published for it")
        os.replace(partial, final)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(partial)
        raise
    logger.info("Update: downloaded and verified %s (%d bytes)", name, received)
    return final


def extract_installer(archive, folder):
    """Take the one installer out of a Windows release archive.

    Written under its bare name, so a path inside the archive has no effect.
    """
    try:
        with zipfile.ZipFile(archive) as zf:
            members = [m for m in zf.infolist() if m.filename.lower().endswith(".exe")]
            if len(members) != 1:
                raise UpdateError(f"expected one installer in the download, found {len(members)}")
            path = os.path.join(folder, re.split(r"[\\/]", members[0].filename)[-1])
            with zf.open(members[0]) as src, open(path, "wb") as dst:
                shutil.copyfileobj(src, dst)
    except zipfile.BadZipFile as e:
        raise UpdateError(f"the download is not a valid archive: {e}") from e
    return path


def _require_free_space(folder, needed):
    free = shutil.disk_usage(folder).free
    if free < needed:
        raise UpdateError(f"not enough disk space in {folder}: {needed / 1e6:.0f} MB needed, {free / 1e6:.0f} MB free")


def prepare_update(info, method, downloads_dir=None, progress=None, cancelled=None):
    """Download, verify and unpack an update without touching the installed copy.

    ``downloads_dir`` is where a disk image goes; it is the user's to open and
    delete, unlike the working folders of the other two methods.

    Raises what :func:`download` raises, having removed whatever it created.
    """
    size = int(info.get("asset_size") or 0)
    if method == DISK_IMAGE:
        folder = downloads_dir or tempfile.gettempdir()
        os.makedirs(folder, exist_ok=True)
        # A folder of its own, so a file already there is never overwritten.
        work_dir = tempfile.mkdtemp(prefix=f"Modan2 {info['version']} ", dir=folder)
    elif method == APPIMAGE:
        target = _running_appimage()
        if target is None:
            raise UpdateError("the running AppImage could not be found")
        # Beside the target: replacing a file is atomic only within one disk.
        work_dir = tempfile.mkdtemp(prefix="." + WORK_DIR_PREFIX, dir=os.path.dirname(target))
    elif method == WINDOWS_INSTALLER:
        work_dir = tempfile.mkdtemp(prefix=WORK_DIR_PREFIX)
    else:
        raise UpdateError(f"this copy of Modan2 cannot update itself ({method})")

    try:
        # The Windows archive and the installer in it exist side by side.
        _require_free_space(work_dir, size * (2 if method == WINDOWS_INSTALLER else 1))
        path = download(info, work_dir, progress, cancelled)
        if method == WINDOWS_INSTALLER:
            archive, path = path, extract_installer(path, work_dir)
            os.unlink(archive)
        elif method == APPIMAGE:
            os.chmod(path, os.stat(target).st_mode | 0o100)
            _require_it_starts(path, work_dir, cancelled)
            return PreparedUpdate(method, path, work_dir, target)
        return PreparedUpdate(method, path, work_dir)
    except BaseException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


def _require_it_starts(appimage, work_dir, cancelled=None):
    """Start the new AppImage once, away from the user's data, before it takes
    the place of one that works.

    An AppImage uses the C library of the system it runs on, so one built on a
    newer distribution does not start on an older one: 0.2.2 needs glibc 2.43
    and fails on Ubuntu 24.04. Without this, updating there would swap a working
    Modan2 for one that disappears without a message.

    ``--self-test`` opens the main window without a display and exits. ``HOME``
    is an empty folder, so the library it creates and opens is not the user's.
    The rest of the environment stays as it is, because whether Modan2 starts can
    depend on it (PyOpenGL chooses its platform by the session type).
    """
    home = os.path.join(work_dir, "trial")
    os.mkdir(home)
    env = _clean_environment() | {"HOME": home, "QT_QPA_PLATFORM": "offscreen"}
    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
        env.pop(name, None)  # they would win over HOME
    log_path = os.path.join(home, "output.txt")
    with open(log_path, "wb") as log:
        # S603: the file has been verified by download().
        process = subprocess.Popen(  # noqa: S603
            [appimage, "--self-test", "--no-splash"],
            cwd=home,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    deadline = time.monotonic() + TRIAL_TIMEOUT
    try:
        while process.poll() is None:
            if cancelled is not None and cancelled():
                raise UpdateCancelled
            if time.monotonic() > deadline:
                raise UpdateError("the new version does not start on this computer: no response")
            time.sleep(0.1)
    finally:
        if process.returncode is None:
            # The whole group: the AppImage runtime runs the program as a child.
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
    if process.returncode != 0:
        output = Path(log_path).read_text(encoding="utf-8", errors="replace")
        logger.error("Update: the new version failed its trial start:\n%s", output)
        # PyInstaller's own "[PYI-...]" line only says that something failed.
        lines = [line.strip() for line in output.splitlines() if line.strip() and not line.startswith("[PYI-")]
        reason = lines[-1] if lines else f"exit code {process.returncode}"
        raise UpdateError(f"the new version does not start on this computer: {reason}")
    shutil.rmtree(home, ignore_errors=True)


def discard(prepared):
    """Delete a prepared update that is not going to be installed."""
    if prepared is not None and prepared.work_dir:
        shutil.rmtree(prepared.work_dir, ignore_errors=True)


# --- Installing ---------------------------------------------------------------


def _clean_environment():
    """This process's environment without what the packaging put into it.

    A frozen build points library and plugin paths at its own folder (for an
    AppImage, a mount that disappears when it exits). The program started next
    must find its own files, not those of the version being replaced.
    """
    env = dict(os.environ)
    for name in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
        original = env.pop(name + "_ORIG", None)
        if original is not None:
            env[name] = original
        elif is_packaged():
            env.pop(name, None)

    own = [os.environ.get("APPDIR"), getattr(sys, "_MEIPASS", None)]
    own = [os.path.normcase(os.path.abspath(p)) for p in own if p]

    def is_own(entry):
        path = os.path.normcase(os.path.abspath(entry)) if entry else ""
        return any(path == root or path.startswith(root + os.sep) for root in own)

    for name, value in list(env.items()):
        if name in ("APPIMAGE", "APPDIR", "ARGV0", "OWD", "_MEIPASS2") or name.startswith("_PYI_"):
            del env[name]
            continue
        entries = value.split(os.pathsep)
        kept = [entry for entry in entries if not is_own(entry)]
        if len(kept) != len(entries):
            if any(kept):
                env[name] = os.pathsep.join(kept)
            else:
                del env[name]
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def _start(command, cwd):
    """Start a program that outlives this one."""
    options = {"cwd": cwd, "env": _clean_environment(), "close_fds": True}
    if sys.platform == "win32":
        import ctypes

        # PyInstaller's bootloader puts the program folder on the DLL search
        # path and child processes inherit it. The installer would then load --
        # and lock -- DLLs from the very folder it has to overwrite.
        ctypes.windll.kernel32.SetDllDirectoryW(None)
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    # S603: a file this module downloaded and verified, or the platform's "open".
    subprocess.Popen(  # noqa: S603
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **options
    )


def _replace_appimage(prepared):
    """Put the new AppImage in the old one's place, keeping the old one beside
    it until the new version has started (:func:`clean_up`).

    The name stays the same although it may contain the old version number:
    launchers and shortcuts point at it.
    """
    previous = prepared.target + PREVIOUS_SUFFIX
    os.replace(prepared.target, previous)
    try:
        os.replace(prepared.path, prepared.target)
    except OSError:
        os.replace(previous, prepared.target)
        raise


def install(prepared, arguments=()):
    """Install a prepared update. Except for a disk image, call this last,
    when Modan2 has closed its windows and its database.

    ``arguments`` are passed on to a restarted AppImage; the Windows installer
    starts the new version without any.

    Raises:
        OSError: the installed copy is unchanged.
    """
    logger.info("Update: installing %s (%s)", prepared.path, prepared.method)
    if prepared.method == WINDOWS_INSTALLER:
        _start([prepared.path, *WINDOWS_INSTALLER_ARGS], cwd=prepared.work_dir)
    elif prepared.method == APPIMAGE:
        _replace_appimage(prepared)
        discard(prepared)
        _start([prepared.target, *arguments], cwd=os.path.dirname(prepared.target))
    else:
        _start(["/usr/bin/open", prepared.path], cwd=os.path.dirname(prepared.path))


def clean_up(older_than=24 * 3600):
    """Delete what earlier updates left behind. Call once Modan2 has started.

    The Windows installer cannot delete itself while running, and the previous
    AppImage is kept until its successor has proved it starts -- which, if this
    runs, it has. Working folders are left alone for a day, since another
    Modan2 window may be downloading into one.
    """
    folders = [(Path(tempfile.gettempdir()), WORK_DIR_PREFIX)]
    appimage = _running_appimage()
    if appimage:
        folders.append((Path(appimage).parent, "." + WORK_DIR_PREFIX))
        with contextlib.suppress(FileNotFoundError):
            os.unlink(appimage + PREVIOUS_SUFFIX)
    for folder, prefix in folders:
        for leftover in folder.glob(prefix + "*"):
            with contextlib.suppress(OSError):
                if leftover.is_dir() and not leftover.is_symlink():
                    if time.time() - leftover.stat().st_mtime > older_than:
                        shutil.rmtree(leftover, ignore_errors=True)
