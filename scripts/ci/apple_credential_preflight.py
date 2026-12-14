#!/usr/bin/env python3
"""Central-only, manually admitted, no-device macOS Apple credential preflight.

No credential/certificate/provider values or subprocess output are ever logged.
This helper deliberately cannot sign or install a product app or modify Apple state.
"""
from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

import repository_apple_physical_device as signing

ROOT_NAME = "central-apple-credential-preflight-v1"
STAGES = (
    "P12_IMPORT", "PRIVATE_KEY_PRESENT", "CERTIFICATE_READ", "CERT_TEAM_MATCH", "CERT_TRUST_VALID",
    "CERT_TRUST_DIAGNOSTIC",
    "CODESIGN", "CODESIGN_VERIFY", "API_AUTH", "API_CERT_ACCESS", "API_CERT_ACCOUNT_MATCH",
    "CLEANUP",
)
SAFE_RESULTS = frozenset((
    "PASS", "NOT_APPLICABLE", "MISSING", "INVALID_P12", "IMPORT_FAILED", "NO_PRIVATE_KEY",
    "AMBIGUOUS", "WRONG_TYPE", "WRONG_TEAM", "READ_FAILED", "CERT_INVALID", "NO_VALID_IDENTITY",
    "SIGN_FAILED", "VERIFY_FAILED",
    "COMPILE_FAILED", "SIGN_INTERNAL_COMPONENT", "SIGN_NO_IDENTITY", "SIGN_NEEDS_INTERACTION", "SIGN_TIMEOUT", "KEYCHAIN_SETUP_FAILED", "INVALID_KEY", "INVALID_JWT", "UNAUTHORIZED_401",
    "FORBIDDEN_403", "NETWORK_ERROR", "HTTP_ERROR", "BAD_RESPONSE", "NOT_VISIBLE",
    "UNEXPECTED_FAILURE", "CLEANUP_FAILED",
    *signing.TRUST_DIAGNOSTICS,
))
MAX_P8_BYTES = 16 * 1024
API_URL = "https://api.appstoreconnect.apple.com/v1/certificates"


# Fixed causes of a failed command, chosen by these Apple message fragments; the message text itself is never kept or printed.
_SIGN_CAUSES = (
    ("errSecInternalComponent", "SIGN_INTERNAL_COMPONENT"),
    ("no identity found", "SIGN_NO_IDENTITY"),
    ("User interaction is not allowed", "SIGN_NEEDS_INTERACTION"),
)


class CommandFailed(RuntimeError):
    """A private command failed; .cause is one fixed safe token (SAFE_RESULTS), never provider text."""
    def __init__(self, message: str, cause: str = "SIGN_FAILED"):
        super().__init__(message)
        self.cause = cause


class PreflightFailure(Exception):
    def __init__(self, stage: str, code: str):
        if stage not in STAGES or code not in SAFE_RESULTS:
            raise ValueError("preflight failure is not a fixed safe category")
        self.stage, self.code = stage, code
        super().__init__("Apple credential preflight failed")


def _call(arguments: list[str], *, input_bytes: bytes | None = None,
          env: dict[str, str] | None = None, timeout: int = 45) -> bytes:
    """Capture private stdout/stderr; never convert a provider error into text evidence."""
    try:
        result = subprocess.run(
            arguments, input=input_bytes, env=env, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise CommandFailed("private command unavailable", "SIGN_TIMEOUT") from exc
    except OSError as exc:
        raise CommandFailed("private command unavailable") from exc
    if result.returncode:
        text = result.stderr.decode("utf-8", "replace")
        cause = next((token for fragment, token in _SIGN_CAUSES if fragment in text), "SIGN_FAILED")
        raise CommandFailed("private command unsuccessful", cause)
    return result.stdout


def _write_secret(path: Path, content: bytes, *, limit: int) -> None:
    if path.exists() or path.is_symlink() or not content or len(content) > limit:
        raise RuntimeError("private file unavailable")
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(content)
    path.chmod(0o600)


def _credentials() -> tuple[str, bytes, str, bytes, str, str]:
    team = os.environ.pop("PREFLIGHT_APPLE_TEAM_ID", "")
    encoded = os.environ.pop("PREFLIGHT_P12_BASE64", "")
    password = os.environ.pop("PREFLIGHT_P12_PASSWORD", "")
    api_encoded = os.environ.pop("PREFLIGHT_ASC_P8_BASE64", "")
    key_id = os.environ.pop("PREFLIGHT_ASC_KEY_ID", "")
    issuer = os.environ.pop("PREFLIGHT_ASC_ISSUER_ID", "")
    if (len(encoded) > ((signing.MAX_P12_BYTES+2)//3)*4 or not encoded.isascii()
            or any(c in encoded for c in "\x00\r\n")):
        encoded = ""
    if (len(api_encoded) > ((MAX_P8_BYTES+2)//3)*4 or not api_encoded.isascii()
            or any(c in api_encoded for c in "\x00\r\n")):
        api_encoded = ""
    try:
        p12 = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        p12 = b""
    try:
        p8 = base64.b64decode(api_encoded, validate=True)
    except (ValueError, binascii.Error):
        p8 = b""
    return team, p12, password, p8, key_id, issuer


def _ecdsa_der_to_jose(raw: bytes) -> bytes:
    """Strict ECDSA ASN.1 DER SEQUENCE of two positive P-256 INTEGERs -> JOSE r||s."""
    if len(raw) < 8 or raw[0] != 0x30:
        raise ValueError("signature invalid")
    pos = 1
    def read_length() -> int:
        nonlocal pos
        if pos >= len(raw):
            raise ValueError("signature invalid")
        length = raw[pos]
        pos += 1
        if length & 0x80:
            n = length & 0x7f
            if n != 1 or pos + n > len(raw):
                raise ValueError("signature invalid")
            length = raw[pos]
            pos += 1
            if length < 128:
                raise ValueError("signature invalid")
        return length
    total = read_length()
    if pos + total != len(raw):
        raise ValueError("signature invalid")
    ints = []
    for _ in range(2):
        if pos >= len(raw) or raw[pos] != 0x02:
            raise ValueError("signature invalid")
        pos += 1
        size = read_length()
        if not 1 <= size <= 33 or pos + size > len(raw):
            raise ValueError("signature invalid")
        value = raw[pos:pos+size]
        pos += size
        if value[0] & 0x80 or (len(value) > 1 and value[0] == 0 and not value[1] & 0x80):
            raise ValueError("signature invalid")
        number = int.from_bytes(value, "big")
        if not 0 < number < 2**256:
            raise ValueError("signature invalid")
        ints.append(number.to_bytes(32, "big"))
    if pos != len(raw):
        raise ValueError("signature invalid")
    return b"".join(ints)


def _b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _jwt(key_file: Path, key_id: str, issuer: str) -> str:
    if re.fullmatch(r"[A-Z0-9]{10}", key_id) is None:
        raise ValueError("credential invalid")
    if str(uuid.UUID(issuer)) != issuer.lower():
        raise ValueError("credential invalid")
    details = _call(["openssl", "pkey", "-in", str(key_file), "-pubout"])
    _write_secret(key_file.parent / "pub.pem", details, limit=4096)
    public = _call(["openssl", "pkey", "-pubin", "-in", str(key_file.parent / "pub.pem"), "-text_pub", "-noout"])
    if b"prime256v1" not in public and b"P-256" not in public:
        raise ValueError("credential invalid")
    timestamp = int(time.time())
    header = {"alg":"ES256", "kid":key_id, "typ":"JWT"}
    payload = {"iss":issuer, "iat":timestamp, "exp":timestamp+600, "aud":"appstoreconnect-v1"}
    message = ".".join(_b64(json.dumps(v,separators=(",",":"),sort_keys=True).encode()) for v in (header,payload))
    der = _call(["openssl", "dgst", "-sha256", "-sign", str(key_file)], input_bytes=message.encode("ascii"))
    return message + "." + _b64(_ecdsa_der_to_jose(der))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _apple_certificates(jwt: str, serial: str | None) -> tuple[int, bytes]:
    query = urllib.parse.urlencode({"filter[serialNumber]":serial} if serial else {"limit":"1"})
    req = urllib.request.Request(API_URL + "?" + query,
        headers={"Authorization":"Bearer " + jwt, "Accept":"application/json"}, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        with opener.open(req, timeout=20) as response:
            status = response.status
            data = response.read(128 * 1024 + 1)
    except urllib.error.HTTPError as exc:
        # Never read/log provider error body/headers or URL (which may contain serial).
        return exc.code, b""
    except (urllib.error.URLError, OSError, TimeoutError):
        return 0, b""
    return status, data


class Preflight:
    def __init__(self, temp: Path):
        if temp.is_symlink() or not temp.is_dir() or not temp.is_absolute():
            raise RuntimeError("invalid runner temp")
        self.root = temp / ROOT_NAME
        self.state = self.root / "keychain-state.json"
        self.keychain = self.root / "preflight.keychain-db"
        self.status = dict.fromkeys(STAGES, "NOT_APPLICABLE")
        self.serial: str | None = None

    def _stage(self, stage: str, result: str) -> None:
        if stage not in STAGES or result not in SAFE_RESULTS:
            raise RuntimeError("invalid safe stage")
        self.status[stage] = result

    def _secure_root(self) -> None:
        if self.root.exists() or self.root.is_symlink():
            raise RuntimeError("private preflight residue is present")
        self.root.mkdir(mode=0o700)
        self.root.chmod(0o700)

    def _create_keychain(self, password: str) -> None:
        search = signing._keychains(_call(["security","list-keychains","-d","user"]), "keychains")
        defaults = signing._keychains(_call(["security","default-keychain","-d","user"]), "keychain")
        if len(defaults) != 1:
            raise RuntimeError("keychain context invalid")
        # Persist safe private cleanup state BEFORE touching the user keychain.
        state = json.dumps({"search":search,"default":defaults[0]},separators=(",", ":")).encode()
        _write_secret(self.state, state, limit=16 * 1024)
        _call(["security","create-keychain","-p",password,str(self.keychain)])
        _call(["security","unlock-keychain","-p",password,str(self.keychain)])
        _call(["security","set-keychain-settings","-lut","21600",str(self.keychain)])

    def _p12(self, team: str, bundle: bytes, password: str, *, certificate_prefixes: tuple[str, ...] = ("Apple Development:", "iOS Development:")) -> None:
        if signing.TEAM_RE.fullmatch(team) is None:
            raise PreflightFailure("CERT_TEAM_MATCH", "MISSING")
        try:
            password_length = len(password.encode("utf-8"))
        except UnicodeError:
            password_length = 1025
        if (not password or password_length > 1024
                or any(c in password for c in "\x00\r\n")):
            raise PreflightFailure("P12_IMPORT", "MISSING")
        if len(bundle) < 32 or len(bundle)>signing.MAX_P12_BYTES or bundle[0] != 0x30:
            raise PreflightFailure("P12_IMPORT", "INVALID_P12")
        _write_secret(self.root/"owner.p12",bundle,limit=signing.MAX_P12_BYTES)
        keychain_password = self.keychain_password = secrets.token_urlsafe(36)
        try:
            self._create_keychain(keychain_password)
        except (RuntimeError, signing.DeviceError):
            raise PreflightFailure("P12_IMPORT", "KEYCHAIN_SETUP_FAILED") from None
        try:
            _call(["security","import",str(self.root/"owner.p12"),"-k",str(self.keychain),"-P",password,
                   "-T","/usr/bin/codesign","-T","/usr/bin/security"])
        except RuntimeError:
            raise PreflightFailure("P12_IMPORT", "IMPORT_FAILED") from None
        try:
            _call(["security","set-key-partition-list","-S","apple-tool:,apple:","-s","-k",keychain_password,str(self.keychain)])
            _call(["security","list-keychains","-d","user","-s",str(self.keychain)])
            _call(["security","default-keychain","-d","user","-s",str(self.keychain)])
        except RuntimeError:
            raise PreflightFailure("P12_IMPORT", "KEYCHAIN_SETUP_FAILED") from None
        self._stage("P12_IMPORT","PASS")
        try:
            found = signing._identity_records(_call(["security","find-identity","-p","codesigning",str(self.keychain)]),valid_only=False)
        except (RuntimeError, signing.DeviceError):
            raise PreflightFailure("PRIVATE_KEY_PRESENT","CERT_INVALID") from None
        if len(found)!=1:
            raise PreflightFailure("PRIVATE_KEY_PRESENT","NO_PRIVATE_KEY" if not found else "AMBIGUOUS")
        self._stage("PRIVATE_KEY_PRESENT","PASS")
        _, common_name = found[0]
        if not common_name.startswith(certificate_prefixes):
            raise PreflightFailure("CERT_TEAM_MATCH","WRONG_TYPE")
        try:
            signed_team, serial = signing._imported_certificate_metadata(self.keychain, found[0][0], command=_call)
        except signing.DeviceError:
            raise PreflightFailure("CERTIFICATE_READ","READ_FAILED") from None
        self._stage("CERTIFICATE_READ","PASS")
        if signed_team != team:
            raise PreflightFailure("CERT_TEAM_MATCH","WRONG_TEAM")
        self.serial = serial
        self._stage("CERT_TEAM_MATCH","PASS")
        try:
            valid = signing._identity_records(_call(["security","find-identity","-v","-p","codesigning",str(self.keychain)]))
        except (RuntimeError, signing.DeviceError):
            raise PreflightFailure("CERT_TRUST_VALID","CERT_INVALID") from None
        if len(valid)!=1 or valid[0] != found[0]:
            if not valid:
                # Read only the selected public certificate. Never treat this
                # diagnostic as evidence that macOS trusts or can sign with it.
                diagnostic = signing._imported_certificate_trust_diagnostic(
                    self.keychain, found[0][0], command=_call,
                )
                self._stage("CERT_TRUST_DIAGNOSTIC", diagnostic)
                if diagnostic == "VALID_LEAF_G3_ISSUER_NOT_IN_KEYCHAIN":
                    try:
                        signing.import_pinned_wwdr_g3(self.keychain, command=_call)
                        valid = signing._identity_records(_call([
                            "security","find-identity","-v","-p","codesigning",str(self.keychain),
                        ]))
                    except (RuntimeError, signing.DeviceError):
                        raise PreflightFailure("CERT_TRUST_VALID","CERT_INVALID") from None
                    if len(valid)==1 and valid[0] == found[0]:
                        self._stage("CERT_TRUST_DIAGNOSTIC", "WWDR_G3_PINNED_INTERMEDIATE_IMPORTED")
            if len(valid)!=1 or valid[0] != found[0]:
                raise PreflightFailure("CERT_TRUST_VALID","NO_VALID_IDENTITY" if not valid else "AMBIGUOUS")
        self._stage("CERT_TRUST_VALID","PASS")
        source, binary = self.root/"probe.c",self.root/"probe"
        _write_secret(source,b"int main(void) { return 0; }\n",limit=1000)
        try:
            _call(["xcrun","clang",str(source),"-o",str(binary)])
        except RuntimeError:
            raise PreflightFailure("CODESIGN","COMPILE_FAILED") from None
        try:
            _call(["codesign","--force","--sign",valid[0][0],"--timestamp=none",str(binary)])
        except RuntimeError as exc:
            raise PreflightFailure("CODESIGN",getattr(exc,"cause","SIGN_FAILED")) from None
        self._stage("CODESIGN","PASS")
        try:
            _call(["codesign","--verify","--strict",str(binary)])
        except RuntimeError:
            raise PreflightFailure("CODESIGN_VERIFY","VERIFY_FAILED") from None
        self._stage("CODESIGN_VERIFY","PASS")

    def import_development(self, bundle: bytes, password: str) -> bool:
        """Adds the permanent Apple Development identity to the run's keychain, so Xcode reuses it for the archive."""
        if (not password or len(password.encode("utf-8", "replace")) > 1024 or any(c in password for c in "\x00\r\n")
                or len(bundle) < 32 or len(bundle) > signing.MAX_P12_BYTES or bundle[0] != 0x30):
            return False
        path = self.root / "development.p12"
        try:
            _write_secret(path, bundle, limit=signing.MAX_P12_BYTES)
            _call(["security","import",str(path),"-k",str(self.keychain),"-P",password,
                   "-T","/usr/bin/codesign","-T","/usr/bin/security"])
            _call(["security","set-key-partition-list","-S","apple-tool:,apple:","-s","-k",self.keychain_password,
                   str(self.keychain)])
            found = signing._identity_records(_call(["security","find-identity","-v","-p","codesigning",str(self.keychain)]))
        except (RuntimeError, OSError, signing.DeviceError):
            return False
        finally:
            path.unlink(missing_ok=True)
        return any(name.startswith(("Apple Development:", "iOS Development:")) for _, name in found)

    def _api(self, pem: bytes, kid: str, issuer: str) -> None:
        if not (0<len(pem)<=MAX_P8_BYTES and pem.startswith(b"-----BEGIN PRIVATE KEY-----")
                and b"-----END PRIVATE KEY-----" in pem):
            raise PreflightFailure("API_AUTH","INVALID_KEY")
        _write_secret(self.root/"api.p8",pem,limit=MAX_P8_BYTES)
        try:
            token = _jwt(self.root/"api.p8",kid,issuer)
        except (ValueError, RuntimeError, OSError):
            raise PreflightFailure("API_AUTH","INVALID_KEY") from None
        status, content = _apple_certificates(token,self.serial)
        if status == 401:
            raise PreflightFailure("API_AUTH","UNAUTHORIZED_401")
        if status == 403:
            self._stage("API_AUTH","PASS")
            raise PreflightFailure("API_CERT_ACCESS","FORBIDDEN_403")
        if status == 0:
            raise PreflightFailure("API_AUTH","NETWORK_ERROR")
        if status != 200:
            raise PreflightFailure("API_AUTH","HTTP_ERROR")
        self._stage("API_AUTH","PASS")
        if len(content)>128*1024:
            raise PreflightFailure("API_CERT_ACCESS","BAD_RESPONSE")
        try:
            data=json.loads(content)
            rows=data["data"]
            if not isinstance(rows,list) or len(rows)>200:
                raise ValueError
        except (UnicodeError, ValueError, KeyError, TypeError):
            raise PreflightFailure("API_CERT_ACCESS","BAD_RESPONSE") from None
        self._stage("API_CERT_ACCESS","PASS")
        if self.serial is None:
            return
        visible=[]
        for row in rows:
            if not isinstance(row,dict) or not isinstance(row.get("attributes"),dict):
                raise PreflightFailure("API_CERT_ACCESS","BAD_RESPONSE")
            visible.append(row["attributes"].get("serialNumber",""))
        self._stage("API_CERT_ACCOUNT_MATCH","PASS" if any(
            isinstance(value,str) and re.fullmatch(r"[0-9A-Fa-f]{1,64}",value) is not None
            and signing._canonical_certificate_serial(value)==self.serial
            for value in visible
        ) else "NOT_VISIBLE")

    def run(self) -> int:
        self._secure_root()
        try:
            team,bundle,password,pem,key_id,issuer=_credentials()
            try:
                self._p12(team,bundle,password)
            except PreflightFailure as exc:
                self._stage(exc.stage,exc.code)
            try:
                self._api(pem,key_id,issuer)
            except PreflightFailure as exc:
                self._stage(exc.stage,exc.code)
        except (RuntimeError, OSError, signing.DeviceError):
            self._stage("P12_IMPORT","UNEXPECTED_FAILURE")
        finally:
            try:
                self.cleanup()
                self._stage("CLEANUP","PASS")
            except (RuntimeError, OSError, ValueError, signing.DeviceError):
                self._stage("CLEANUP","CLEANUP_FAILED")
        for key,value in self.status.items():
            print(key+"="+value)
        must_pass=("P12_IMPORT","PRIVATE_KEY_PRESENT","CERTIFICATE_READ","CERT_TEAM_MATCH","CERT_TRUST_VALID", "CODESIGN","CODESIGN_VERIFY","API_AUTH","API_CERT_ACCESS","CLEANUP")
        return 0 if all(self.status[k]=="PASS" for k in must_pass) and self.status["API_CERT_ACCOUNT_MATCH"] in ("PASS","NOT_APPLICABLE") else 1

    def cleanup(self) -> None:
        if self.root.is_symlink():
            raise RuntimeError("private cleanup symlink")
        if not self.root.exists():
            return
        if not self.root.is_dir():
            raise RuntimeError("private cleanup target invalid")
        errors=[]
        # Remove credential/probe payloads before potentially failing keychain
        # commands. Only recovery state and the managed keychain can remain.
        for path in self.root.iterdir():
            if path in (self.state, self.keychain):
                continue
            try:
                if path.is_symlink() or not path.is_dir():
                    path.unlink()
                else:
                    shutil.rmtree(path)
            except OSError:
                errors.append("private-file")
        if self.state.exists() or self.state.is_symlink():
            try:
                if (self.state.is_symlink() or not self.state.is_file()
                        or self.state.stat().st_size > 16 * 1024):
                    raise ValueError
                state=json.loads(self.state.read_text(encoding="utf-8"))
                search=state["search"]
                default=state["default"]
                if (set(state)!={"search","default"} or not isinstance(search,list)
                    or any(not isinstance(v,str) or not v.startswith("/") or any(c in v for c in "\x00\r\n") for v in search)
                    or not isinstance(default,str) or not default.startswith("/") or any(c in default for c in "\x00\r\n")):
                    raise ValueError
            except (OSError,ValueError,RuntimeError,KeyError,TypeError):
                errors.append("context")
            else:
                for command in (
                    *([["security","list-keychains","-d","user","-s",*search]] if search else []),
                    ["security","default-keychain","-d","user","-s",default],
                ):
                    try:
                        _call(command)
                    except RuntimeError:
                        errors.append("context")
        elif self.keychain.exists() or self.keychain.is_symlink():
            errors.append("context")
        if self.keychain.exists() or self.keychain.is_symlink():
            try:
                if self.keychain.is_symlink():
                    raise RuntimeError("managed keychain symlink")
                _call(["security","delete-keychain",str(self.keychain)])
            except RuntimeError:
                errors.append("keychain")
        if errors or self.keychain.exists() or self.keychain.is_symlink():
            raise RuntimeError("private keychain cleanup failed")
        self.state.unlink(missing_ok=True)
        self.root.rmdir()
        if self.root.exists() or self.root.is_symlink():
            raise RuntimeError("private cleanup residue")


def _admission() -> Path:
    if (os.environ.get("GITHUB_REPOSITORY")!="StreamScapeTV/ci-workflows"
            or os.environ.get("GITHUB_REF")!="refs/heads/main"
            or os.environ.get("GITHUB_EVENT_NAME")!="workflow_dispatch"
            or os.environ.get("RUNNER_OS")!="macOS"
            or os.environ.get("RUNNER_ENVIRONMENT")!="github-hosted"):
        raise RuntimeError("preflight request is not approved")
    root=Path(os.environ.get("RUNNER_TEMP",""))
    if not root.is_absolute() or not root.is_dir() or root.is_symlink():
        raise RuntimeError("preflight runner temp invalid")
    return root


OWNER_MAC_RUNNER_LABEL = "macos-latest-xl"


def _distribution_admission() -> Path:
    """Admit github-hosted macOS, or the owner's self-hosted Mac (label macos-latest-xl) for ci-workflows only."""
    environment = os.environ.get("RUNNER_ENVIRONMENT")
    checks = (
        ("repository", os.environ.get("GITHUB_REPOSITORY") == "StreamScapeTV/ci-workflows"),
        ("runner_os", os.environ.get("RUNNER_OS") == "macOS"),
        ("runner_environment", environment in ("github-hosted", "self-hosted")),
        ("runner_label", environment != "self-hosted"
            or os.environ.get("CI_APPLE_RUNNER_LABEL") == OWNER_MAC_RUNNER_LABEL),
    )
    for name, ok in checks:
        if not ok:
            raise RuntimeError(f"distribution signing request is not approved: {name}")
    root = Path(os.environ.get("RUNNER_TEMP", ""))
    if not root.is_absolute() or not root.is_dir() or root.is_symlink():
        raise RuntimeError("distribution signing runner temp invalid")
    return root


def _distribution_credentials() -> tuple[str, bytes, str]:
    team = os.environ.pop("CI_APPLE_TEAM_ID", "")
    encoded = os.environ.pop("CI_APPLE_DISTRIBUTION_P12_BASE64", "")
    password = os.environ.pop("CI_APPLE_DISTRIBUTION_P12_PASSWORD", "")
    if (len(encoded) > ((signing.MAX_P12_BYTES + 2) // 3) * 4 or not encoded.isascii()
            or any(character in encoded for character in "\x00\r\n")):
        encoded = ""
    try:
        bundle = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        bundle = b""
    return team, bundle, password


def _development_credentials() -> tuple[bytes, str] | None:
    """The optional permanent Apple Development identity; None when the secret is not set."""
    encoded = os.environ.pop("CI_APPLE_DEVELOPMENT_P12_BASE64", "")
    password = os.environ.pop("CI_APPLE_DEVELOPMENT_P12_PASSWORD", "")
    if not encoded:
        return None
    if len(encoded) > ((signing.MAX_P12_BYTES + 2) // 3) * 4 or not encoded.isascii():
        return b"", password
    try:
        return base64.b64decode(encoded, validate=True), password
    except (ValueError, binascii.Error):
        return b"", password


def distribution_setup(root: Path) -> int:
    """Prepare one ephemeral Apple Distribution identity for TestFlight only."""
    preflight = Preflight(root)
    preflight.root = root / "central-apple-distribution-signing-v1"
    preflight.state = preflight.root / "keychain-state.json"
    preflight.keychain = preflight.root / "distribution.keychain-db"
    preflight._secure_root()
    team, bundle, password = _distribution_credentials()
    development = _development_credentials()
    try:
        preflight._p12(team, bundle, password, certificate_prefixes=("Apple Distribution:",))
    except PreflightFailure as exc:
        raise RuntimeError(f"Apple Distribution signing setup failed ({exc.stage}={exc.code})") from None
    print("APPLE_DISTRIBUTION_SIGNING=PASS")
    # Without it the archive still works: Xcode creates a throwaway certificate, which the job revokes afterwards.
    if development is None:
        print("APPLE_DEVELOPMENT_SIGNING=NOT_CONFIGURED")
    else:
        print("APPLE_DEVELOPMENT_SIGNING=" + ("PASS" if preflight.import_development(*development) else "FAILED"))
    return 0


def distribution_cleanup(root: Path) -> int:
    preflight = Preflight(root)
    preflight.root = root / "central-apple-distribution-signing-v1"
    preflight.state = preflight.root / "keychain-state.json"
    preflight.keychain = preflight.root / "distribution.keychain-db"
    preflight.cleanup()
    print("APPLE_DISTRIBUTION_SIGNING_CLEANUP=PASS")
    return 0


def main(argv: list[str]|None=None) -> int:
    arguments=sys.argv[1:] if argv is None else argv
    if arguments not in (["run"],["cleanup"],["distribution-setup"],["distribution-cleanup"]):
        return 2
    try:
        os.umask(0o077)
        root = _distribution_admission() if arguments[0].startswith("distribution-") else _admission()
        if arguments == ["distribution-setup"]:
            return distribution_setup(root)
        if arguments == ["distribution-cleanup"]:
            return distribution_cleanup(root)
        preflight=Preflight(root)
        if arguments==["cleanup"]:
            preflight.cleanup()
            print("PREFLIGHT_CLEANUP=PASS")
            return 0
        return preflight.run()
    except (RuntimeError,OSError,ValueError,signing.DeviceError) as exc:
        print("PREFLIGHT_CLEANUP_OR_ADMISSION=FAIL")
        # Messages of these errors are fixed check names, never credential values.
        if isinstance(exc,(RuntimeError,signing.DeviceError)):
            print(f"PREFLIGHT_FAILED_CHECK={exc}")
        elif isinstance(exc,OSError):
            # An OS error names the failed call (errno and its text), never a credential; the file path is not printed.
            print(f"PREFLIGHT_FAILED_CHECK=os_error {type(exc).__name__} errno={exc.errno} {exc.strerror}")
        else:
            # Other exception messages may carry paths or values: print the class only.
            print(f"PREFLIGHT_FAILED_CHECK={type(exc).__name__}")
        return 2


if __name__=="__main__":
    raise SystemExit(main())
