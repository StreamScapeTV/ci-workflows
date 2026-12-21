from __future__ import annotations

import base64
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"scripts/ci"))
import apple_credential_preflight as preflight
from tests.test_repository_apple_physical_device import (
    SIGNING_CERT_DER, SIGNING_CERT_FINGERPRINT, SIGNING_CERT_NAME, SIGNING_CERT_PEM,
)


class CredentialPreflightTests(unittest.TestCase):
    def test_fixed_workflow_never_exposes_root_secrets_to_a_caller_or_pr(self) -> None:
        workflow=yaml.safe_load((ROOT/".github/workflows/apple-credential-preflight.yml").read_text())
        self.assertEqual(workflow["on"],{"workflow_dispatch":None})
        self.assertEqual(workflow["permissions"],{"contents":"read"})
        job=workflow["jobs"]["preflight"]
        self.assertEqual(job["runs-on"],"macos-latest")
        self.assertIn("refs/heads/main",job["if"])
        self.assertIn("StreamScapeTV/ci-workflows",job["if"])
        self.assertIn("workflow_dispatch",job["if"])
        secret_step=next(s for s in job["steps"] if s.get("name","").startswith("Verify configured"))
        self.assertEqual(set(secret_step["env"])-{"RUNNER_ENVIRONMENT"},{
            "PREFLIGHT_P12_BASE64","PREFLIGHT_P12_PASSWORD","PREFLIGHT_APPLE_TEAM_ID",
            "PREFLIGHT_ASC_P8_BASE64","PREFLIGHT_ASC_KEY_ID","PREFLIGHT_ASC_ISSUER_ID"})
        self.assertTrue(all("secrets." in value for key,value in secret_step["env"].items() if key!="RUNNER_ENVIRONMENT"))
        self.assertIn('github-hosted',str(job["steps"]))
        distribution_step=next(s for s in job["steps"] if s.get("name", "").endswith("Distribution signing identity"))
        self.assertEqual(set(distribution_step["env"]), {
            "CI_APPLE_TEAM_ID", "CI_APPLE_DISTRIBUTION_P12_BASE64", "CI_APPLE_DISTRIBUTION_P12_PASSWORD",
        })
        self.assertIn("distribution-setup", distribution_step["run"])
        self.assertNotIn("workflow_call",str(workflow))
        self.assertNotIn("pull_request",str(workflow))
        self.assertNotIn("id-token",str(workflow))
        self.assertIn("always()",job["steps"][-1]["if"])
        self.assertNotIn("secrets.",str(job["steps"][-1]))
        self.assertIn("distribution-cleanup",job["steps"][-1]["run"])

    def test_ecdsa_jose_der_is_exact_64_bytes_and_rejects_malformed(self):
        raw=bytes.fromhex("3006020101020102")
        converted=preflight._ecdsa_der_to_jose(raw)
        self.assertEqual(converted,bytes(31)+b"\x01"+bytes(31)+b"\x02")
        self.assertEqual(len(converted),64)
        for candidate in (b"",raw+b"\x00",bytes.fromhex("30060201ff020102"),bytes.fromhex("3006020100020102"),bytes.fromhex("3008020101020102")):
            with self.subTest(candidate=candidate),self.assertRaises(ValueError):
                preflight._ecdsa_der_to_jose(candidate)

    def test_public_certificate_read_failure_does_not_accuse_credentials(self):
        with tempfile.TemporaryDirectory() as td:
            p=preflight.Preflight(Path(td))
            inventory=f'1) {SIGNING_CERT_FINGERPRINT} "{SIGNING_CERT_NAME}"\n1 identity found\n'.encode()
            calls=[]
            def command(args,**_kwargs):
                calls.append(args)
                if args[:2]==['security','find-identity']:
                    return inventory
                if args[:2]==['security','find-certificate']:
                    raise RuntimeError('private certificate tool error')
                return b''
            credentials=('ABCDE12345',b'\x30'+b'a'*63,'synthetic-password',b'','','')
            with (patch.object(p,'_create_keychain'),patch.object(preflight,'_credentials',return_value=credentials),
                  patch.object(preflight,'_call',side_effect=command)):
                output=io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(p.run(),1)
            self.assertIn('P12_IMPORT=PASS',output.getvalue())
            self.assertIn('PRIVATE_KEY_PRESENT=PASS',output.getvalue())
            self.assertIn('CERTIFICATE_READ=READ_FAILED',output.getvalue())
            self.assertIn('CERT_TEAM_MATCH=NOT_APPLICABLE',output.getvalue())
            self.assertIn('API_AUTH=INVALID_KEY',output.getvalue())
            self.assertIn('CLEANUP=PASS',output.getvalue())
            self.assertNotIn('private certificate tool error',output.getvalue())
            self.assertNotIn(['openssl','pkcs12'],[args[:2] for args in calls])
            self.assertFalse(p.root.exists())

    def test_api_status_is_fixed_without_provider_values(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            for status,expected_stage,expected_result in ((401,"API_AUTH","UNAUTHORIZED_401"),(403,"API_CERT_ACCESS","FORBIDDEN_403"),(0,"API_AUTH","NETWORK_ERROR"),(500,"API_AUTH","HTTP_ERROR")):
                with self.subTest(status=status):
                    p=preflight.Preflight(root)
                    p._secure_root()
                    with patch.object(preflight,"_jwt",return_value="private-token"),patch.object(preflight,"_apple_certificates",return_value=(status,b"")):
                        with self.assertRaises(preflight.PreflightFailure) as fail:
                            p._api(b"-----BEGIN PRIVATE KEY-----\nprivate\n-----END PRIVATE KEY-----", "AAAAA12345", "fd8567df-5955-4ae5-bf23-13e023d10a6d")
                    self.assertEqual((fail.exception.stage,fail.exception.code),(expected_stage,expected_result))
                    self.assertNotIn("private",str(fail.exception))
                    p.cleanup()
            p=preflight.Preflight(root)
            p._secure_root()
            p.serial="ABCDEF"
            payload=json.dumps({"data":[{"attributes":{"serialNumber":"000abcdef"}}]}).encode()
            with patch.object(preflight,"_jwt",return_value="hidden.jwt"),patch.object(preflight,"_apple_certificates",return_value=(200,payload)) as request:
                p._api(b"-----BEGIN PRIVATE KEY-----\nprivate\n-----END PRIVATE KEY-----","AAAAA12345","fd8567df-5955-4ae5-bf23-13e023d10a6d")
            self.assertEqual(p.status["API_AUTH"],"PASS")
            self.assertEqual(p.status["API_CERT_ACCESS"],"PASS")
            self.assertEqual(p.status["API_CERT_ACCOUNT_MATCH"],"PASS")
            self.assertEqual(request.call_args.args[1],"ABCDEF")
            p.cleanup()

    def test_run_uses_isolated_keychain_and_cleans_all_state(self):
        fingerprint=SIGNING_CERT_FINGERPRINT
        common_name=SIGNING_CERT_NAME
        trace=[]
        with tempfile.TemporaryDirectory() as td:
            tmp=Path(td)
            original="/Users/runner/Library/Keychains/login.keychain-db"
            def private_call(args,**kwargs):
                trace.append(args)
                if args[:2]==["security","list-keychains"] and len(args)==4:
                    return f'"{original}"\n'.encode()
                if args[:2]==["security","default-keychain"] and len(args)==4:
                    return f'"{original}"\n'.encode()
                if args[:2]==["security","create-keychain"]:
                    Path(args[-1]).write_bytes(b"stub")
                if args[:2]==["security","delete-keychain"]:
                    Path(args[-1]).unlink()
                if args[:3]==["security","find-identity","-p"]:
                    return (f'Matching identities\n  1) {fingerprint} "{common_name}"\n1 identity found\n'
                            f'Valid identities only\n  1) {fingerprint} "{common_name}"\n1 valid identity found\n').encode()
                if args[:3]==["security","find-identity","-v"]:
                    return f'  1) {fingerprint} "{common_name}"\n1 valid identity found\n'.encode()
                if args[:2]==["security","find-certificate"]:
                    return SIGNING_CERT_PEM
                if args[:2]==["openssl","pkcs12"]:
                    self.fail('must not decrypt a natively imported P12 a second time')
                if args[:2]==["xcrun","clang"]:
                    Path(args[-1]).write_bytes(b"mach-o")
                return b""
            p=preflight.Preflight(tmp)
            def cred():
                return "ABCDE12345",b"\x30"+b"x"*63,"private-password",b"-----BEGIN PRIVATE KEY-----\nfoo\n-----END PRIVATE KEY-----","AAAAA12345","fd8567df-5955-4ae5-bf23-13e023d10a6d"
            proof=json.dumps({"data":[{"attributes":{"serialNumber":"123ABC"}}]}).encode()
            with patch.object(preflight,"_credentials",side_effect=cred),patch.object(preflight,"_call",side_effect=private_call),patch.object(preflight,"_jwt",return_value="hidden.jwt"),patch.object(preflight,"_apple_certificates",return_value=(200,proof)):
                output=io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(p.run(),0)
            self.assertIn("P12_IMPORT=PASS",output.getvalue())
            self.assertIn("API_CERT_ACCOUNT_MATCH=PASS",output.getvalue())
            self.assertIn("CERTIFICATE_READ=PASS",output.getvalue())
            self.assertIn("CLEANUP=PASS",output.getvalue())
            for private in ("private-password","ABCDE12345",fingerprint,"123ABC","hidden.jwt",str(tmp),common_name):
                self.assertNotIn(private,output.getvalue())
            self.assertFalse((tmp/preflight.ROOT_NAME).exists())
            self.assertTrue(any(args[:2]==["codesign","--force"] for args in trace))
            self.assertTrue(any(args[:2]==["codesign","--verify"] for args in trace))
            self.assertTrue(any(args[:2]==["security","delete-keychain"] for args in trace))

    def test_real_ou_match_with_different_display_suffix_passes_preflight(self):
        fingerprint=SIGNING_CERT_FINGERPRINT
        name=SIGNING_CERT_NAME
        original="/Users/runner/login.keychain-db"
        with tempfile.TemporaryDirectory() as td:
            temp=Path(td)
            def command(args,**kwargs):
                if args[:2]==["security","list-keychains"] and len(args)==4:
                    return f'"{original}"\n'.encode()
                if args[:2]==["security","default-keychain"] and len(args)==4:
                    return f'"{original}"\n'.encode()
                if args[:2]==["security","create-keychain"]:
                    Path(args[-1]).write_bytes(b"keychain")
                if args[:2]==["security","delete-keychain"]:
                    Path(args[-1]).unlink()
                if args[:3]==["security","find-identity","-p"]:
                    return (f'Matching identities\n1) {fingerprint} "{name}"\n1 identity found\n'
                            f'Valid identities only\n1) {fingerprint} "{name}"\n1 valid identity found\n').encode()
                if args[:3]==["security","find-identity","-v"]:
                    return f'1) {fingerprint} "{name}"\n1 valid identity found\n'.encode()
                if args[:2]==["security","find-certificate"]:
                    return SIGNING_CERT_PEM
                if args[:2]==["openssl","pkcs12"]:
                    self.fail('must not decrypt a natively imported P12 a second time')
                if args[:2]==["xcrun","clang"]:
                    Path(args[-1]).write_bytes(b"binary")
                return b""
            p=preflight.Preflight(temp)
            pem=b"-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----"
            creds=("ABCDE12345",b"\x30"+b"a"*63,"secret-password",pem,"ABCDE12345","fd8567df-5955-4ae5-bf23-13e023d10a6d")
            response=json.dumps({"data":[{"attributes":{"serialNumber":"123ABC"}}]}).encode()
            with patch.object(preflight,"_credentials",return_value=creds),patch.object(preflight,"_call",side_effect=command),patch.object(preflight,"_jwt",return_value="private"),patch.object(preflight,"_apple_certificates",return_value=(200,response)):
                output=io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(p.run(),0)
            self.assertIn("CERT_TEAM_MATCH=PASS",output.getvalue())
            self.assertNotIn("CERT_NAME_POLICY",output.getvalue())
            self.assertIn("CODESIGN_VERIFY=PASS",output.getvalue())
            self.assertFalse((temp/preflight.ROOT_NAME).exists())
            self.assertNotIn("PERSON1234",output.getvalue())

    def test_p12_password_import_failure_is_sanitized_and_cleaned(self):
        with tempfile.TemporaryDirectory() as td:
            temp=Path(td)
            original="/Users/runner/login.keychain-db"
            commands=[]
            def command(args,**kwargs):
                commands.append(args)
                if args[:2]==["security","list-keychains"] and len(args)==4:
                    return f'"{original}"\n'.encode()
                if args[:2]==["security","default-keychain"] and len(args)==4:
                    return f'"{original}"\n'.encode()
                if args[:2]==["security","create-keychain"]:
                    Path(args[-1]).write_bytes(b"keychain")
                if args[:2]==["security","import"]:
                    raise RuntimeError("sensitive-provider-stderr")
                if args[:2]==["security","delete-keychain"]:
                    Path(args[-1]).unlink()
                return b""
            creds=("ABCDE12345",b"\x30"+b"a"*63,"private-password",b"", "", "")
            p=preflight.Preflight(temp)
            with patch.object(preflight,"_credentials",return_value=creds),patch.object(preflight,"_call",side_effect=command):
                out=io.StringIO()
                with redirect_stdout(out):
                    self.assertEqual(p.run(),1)
            self.assertIn("P12_IMPORT=IMPORT_FAILED",out.getvalue())
            self.assertIn("API_AUTH=INVALID_KEY",out.getvalue())
            self.assertNotIn("sensitive",out.getvalue())
            self.assertNotIn("private-password",out.getvalue())
            self.assertFalse((temp/preflight.ROOT_NAME).exists())
            self.assertTrue(any(a[:2]==["security","delete-keychain"] for a in commands))

    def test_public_leaf_trust_diagnostics_are_bounded_and_never_change_policy(self):
        import ssl
        fake_intermediate = ssl.DER_cert_to_PEM_cert(SIGNING_CERT_DER[:-1] + bytes([
            SIGNING_CERT_DER[-1] ^ 1,
        ])).encode('ascii')
        g3 = (
            (('commonName', 'Apple Worldwide Developer Relations Certification Authority'),),
            (('organizationalUnitName', 'G3'),),
            (('organizationName', 'Apple Inc.'),),
            (('countryName', 'US'),),
        )
        leaf_template = {
            'subject': ((('commonName', 'Synthetic Leaf'),),),
            'issuer': g3,
            'notBefore': 'Jan  1 00:00:00 2020 GMT',
            'notAfter': 'Jan  1 00:00:00 2099 GMT',
        }
        issuer = {'subject': g3}
        for label, public, validity, expected in (
            ('missing-issuer', SIGNING_CERT_PEM, leaf_template,
             'VALID_LEAF_G3_ISSUER_NOT_IN_KEYCHAIN'),
            ('present-issuer', SIGNING_CERT_PEM + fake_intermediate, leaf_template,
             'VALID_LEAF_G3_ISSUER_IN_KEYCHAIN'),
            ('expired', SIGNING_CERT_PEM, {**leaf_template, 'notAfter': 'Jan  1 00:00:00 2020 GMT'},
             'LEAF_EXPIRED'),
            ('future', SIGNING_CERT_PEM, {**leaf_template, 'notBefore': 'Jan  1 00:00:00 2099 GMT'},
             'LEAF_NOT_YET_VALID'),
            ('different-issuer', SIGNING_CERT_PEM, {**leaf_template, 'issuer': leaf_template['subject']},
             'VALID_LEAF_OTHER_ISSUER'),
        ):
            with self.subTest(case=label),tempfile.TemporaryDirectory() as td:
                keychain = Path(td) / 'private.keychain-db'
                def command(argv):
                    self.assertEqual(argv[:3], ['security', 'find-certificate', '-a'])
                    return public
                decoded = [validity] + ([issuer] if label == 'present-issuer' else [])
                with patch.object(preflight.signing.ssl._ssl, '_test_decode_cert', side_effect=decoded):
                    actual = preflight.signing._imported_certificate_trust_diagnostic(
                        keychain, SIGNING_CERT_FINGERPRINT, command=command)
                self.assertEqual(actual, expected)
        with tempfile.TemporaryDirectory() as td:
            with patch.object(preflight.signing.ssl._ssl, '_test_decode_cert',
                              side_effect=RuntimeError('private certificate value')):
                self.assertEqual(preflight.signing._imported_certificate_trust_diagnostic(
                    Path(td) / 'private.keychain-db', SIGNING_CERT_FINGERPRINT,
                    command=lambda args: SIGNING_CERT_PEM), 'UNDETERMINED')
            self.assertEqual(preflight.signing._imported_certificate_trust_diagnostic(
                Path(td) / 'private.keychain-db', SIGNING_CERT_FINGERPRINT,
                command=lambda args: b'private invalid PEM output'), 'UNDETERMINED')

    def test_private_key_present_but_security_trust_invalid_does_not_codesign(self):
        fingerprint=SIGNING_CERT_FINGERPRINT
        name=SIGNING_CERT_NAME
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            pre=preflight.Preflight(root)
            pre._secure_root()
            original="/Users/runner/login.keychain-db"
            calls=[]
            def private(args,**kwargs):
                calls.append(args)
                if args[:2]==["security","list-keychains"] and len(args)==4:
                    return f'"{original}"\n'.encode()
                if args[:2]==["security","default-keychain"] and len(args)==4:
                    return f'"{original}"\n'.encode()
                if args[:2]==["security","create-keychain"]:
                    Path(args[-1]).write_bytes(b"keychain")
                if args[:2]==["security","delete-keychain"]:
                    Path(args[-1]).unlink()
                if args[:3]==["security","find-identity","-p"]:
                    return (f'Matching identities\n1) {fingerprint} "{name}"\n1 identity found\n'
                            f'Valid identities only\n0 valid identities found\n').encode()
                if args[:3]==["security","find-identity","-v"]:
                    return b"0 valid identities found\n"
                if args[:2]==["security","find-certificate"]:
                    return SIGNING_CERT_PEM
                return b""
            with patch.object(preflight,"_call",side_effect=private):
                with self.assertRaises(preflight.PreflightFailure) as caught:
                    pre._p12("ABCDE12345",b"\x30"+b"a"*63,"private-password")
                self.assertEqual((caught.exception.stage,caught.exception.code),("CERT_TRUST_VALID","NO_VALID_IDENTITY"))
                pre.cleanup()
            self.assertEqual(pre.status["PRIVATE_KEY_PRESENT"],"PASS")
            self.assertEqual(pre.status["CERT_TEAM_MATCH"],"PASS")
            self.assertEqual(pre.status["CERT_TRUST_DIAGNOSTIC"], "VALID_LEAF_OTHER_ISSUER")
            self.assertNotIn("codesign",[args[0] for args in calls])
            self.assertFalse((root/preflight.ROOT_NAME).exists())

    def test_missing_g3_intermediate_retries_security_before_codesign(self):
        fingerprint = SIGNING_CERT_FINGERPRINT
        name = SIGNING_CERT_NAME
        key_backed = (
            'Matching identities\n'
            f'1) {fingerprint} "{name}" (CSSMERR_TP_NOT_TRUSTED)\n'
            '1 identity found\n'
            'Valid identities only\n'
            '0 valid identities found\n'
        ).encode()
        valid = f'1) {fingerprint} "{name}"\n1 valid identity found\n'.encode()
        with tempfile.TemporaryDirectory() as td:
            pre = preflight.Preflight(Path(td))
            pre._secure_root()
            repaired = False
            calls: list[list[str]] = []

            def command(argv, **_kwargs):
                calls.append(argv)
                if argv[:3] == ['security', 'find-identity', '-p']:
                    return key_backed
                if argv[:3] == ['security', 'find-identity', '-v']:
                    return valid if repaired else b'0 valid identities found\n'
                return b''

            def repair(keychain, *, command):
                nonlocal repaired
                self.assertEqual(keychain, pre.keychain)
                self.assertIs(command, preflight._call)
                repaired = True

            with (patch.object(pre, '_create_keychain'),
                  patch.object(preflight, '_call', side_effect=command),
                  patch.object(preflight.signing, '_imported_certificate_metadata',
                               return_value=('ABCDE12345', '000123ABC')),
                  patch.object(preflight.signing, '_imported_certificate_trust_diagnostic',
                               return_value='VALID_LEAF_G3_ISSUER_NOT_IN_KEYCHAIN'),
                  patch.object(preflight.signing, 'import_pinned_wwdr_g3', side_effect=repair) as imported):
                pre._p12('ABCDE12345', b'\x30' + b'x' * 63, 'private-password')
            imported.assert_called_once()
            self.assertEqual(pre.serial, '000123ABC')
            self.assertEqual(pre.status['CERT_TRUST_DIAGNOSTIC'], 'WWDR_G3_PINNED_INTERMEDIATE_IMPORTED')
            self.assertEqual(pre.status['CERT_TRUST_VALID'], 'PASS')
            self.assertEqual(pre.status['CODESIGN'], 'PASS')
            self.assertEqual(pre.status['CODESIGN_VERIFY'], 'PASS')
            self.assertEqual(sum('-v' in call for call in calls), 2)
            pre.cleanup()

    def test_cleanup_always_purges_credentials_and_probes_then_retries_the_keychain_delete(self):
        with tempfile.TemporaryDirectory() as td:
            p=preflight.Preflight(Path(td))
            p._secure_root()
            p.keychain.write_bytes(b'synthetic-keychain')
            for name in ('owner.p12','api.p8','pub.pem','leaf.pem','probe.c','probe'):
                (p.root/name).write_bytes(b'synthetic-private-payload')
            nested=p.root/'central-apple-public-leaf-interrupted'
            nested.mkdir()
            (nested/'leaf.pem').write_bytes(b'synthetic-public-leaf')
            calls=[]
            failing=True
            def command(args,**_kwargs):
                calls.append(args)
                for name in ('owner.p12','api.p8','probe.c','probe'):
                    self.assertFalse((p.root/name).exists())
                if failing:
                    raise RuntimeError('synthetic-private-failure')
                if args[1]=='delete-keychain':
                    p.keychain.unlink()
                return b''
            with patch.object(preflight,'_call',side_effect=command):
                with self.assertRaisesRegex(RuntimeError,'private keychain cleanup failed'):
                    p.cleanup()
                self.assertEqual({path.name for path in p.root.iterdir()},{p.keychain.name})
                failing=False
                p.cleanup()
            self.assertEqual([a[:2] for a in calls],[["security","list-keychains"],["security","delete-keychain"]]*2)
            self.assertFalse(p.root.exists())

    def test_cleanup_result_never_overwrites_successful_credential_stages(self):
        with tempfile.TemporaryDirectory() as td:
            p=preflight.Preflight(Path(td))
            def signing(*_args):
                for stage in ('P12_IMPORT','PRIVATE_KEY_PRESENT','CERTIFICATE_READ','CERT_TEAM_MATCH','CERT_TRUST_VALID','CODESIGN','CODESIGN_VERIFY'):
                    p._stage(stage,'PASS')
            def api(*_args):
                p._stage('API_AUTH','PASS')
                p._stage('API_CERT_ACCESS','PASS')
            with (patch.object(preflight,'_credentials',return_value=('ABCDE12345',b'x','synthetic-password',b'x','key','issuer')),
                  patch.object(p,'_p12',side_effect=signing),patch.object(p,'_api',side_effect=api),
                  patch.object(p,'cleanup',side_effect=RuntimeError('private-cleanup-error'))):
                output=io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(p.run(),1)
            self.assertIn('P12_IMPORT=PASS',output.getvalue())
            self.assertIn('CODESIGN_VERIFY=PASS',output.getvalue())
            self.assertIn('CLEANUP=CLEANUP_FAILED',output.getvalue())
            self.assertNotIn('private-cleanup-error',output.getvalue())
            p.cleanup()

    def test_invalid_team_does_not_suppress_independent_api_diagnostic(self):
        with tempfile.TemporaryDirectory() as td:
            p=preflight.Preflight(Path(td))
            credentials=("WRONG",b"\x30"+b"x"*63,"private-password",b"-----BEGIN PRIVATE KEY-----\na\n-----END PRIVATE KEY-----","AAAAA12345","fd8567df-5955-4ae5-bf23-13e023d10a6d")
            with patch.object(preflight,"_credentials",return_value=credentials),patch.object(preflight,"_jwt",return_value="jwt"),patch.object(preflight,"_apple_certificates",return_value=(401,b"")):
                output=io.StringIO()
                with redirect_stdout(output):
                    self.assertEqual(p.run(),1)
            self.assertIn("CERT_TEAM_MATCH=MISSING",output.getvalue())
            self.assertIn("API_AUTH=UNAUTHORIZED_401",output.getvalue())
            self.assertFalse((Path(td)/preflight.ROOT_NAME).exists())

    def test_bounded_authentication_and_no_device_admission(self):
        env={"GITHUB_REPOSITORY":"StreamScapeTV/ci-workflows","GITHUB_REF":"refs/heads/main", "GITHUB_EVENT_NAME":"workflow_dispatch","RUNNER_OS":"macOS","RUNNER_ENVIRONMENT":"github-hosted"}
        with tempfile.TemporaryDirectory() as td:
            env["RUNNER_TEMP"]=td
            with patch.dict(preflight.os.environ,env,clear=True):
                self.assertEqual(preflight._admission(),Path(td))
            for key,value in (("GITHUB_EVENT_NAME","pull_request"),("GITHUB_REF","refs/heads/test"),("RUNNER_ENVIRONMENT","self-hosted"),("RUNNER_OS","Linux")):
                changed={**env,key:value}
                with patch.dict(preflight.os.environ,changed,clear=True),self.assertRaises(RuntimeError):
                    preflight._admission()


    def test_distribution_admission_accepts_owner_self_hosted_mac_only(self):
        base={"GITHUB_REPOSITORY":"StreamScapeTV/ci-workflows","RUNNER_OS":"macOS","RUNNER_ENVIRONMENT":"self-hosted","CI_APPLE_RUNNER_LABEL":"macos-latest-xl"}
        with tempfile.TemporaryDirectory() as td:
            base["RUNNER_TEMP"]=td
            with patch.dict(preflight.os.environ,base,clear=True):
                self.assertEqual(preflight._distribution_admission(),Path(td))
            with patch.dict(preflight.os.environ,{**base,"RUNNER_ENVIRONMENT":"github-hosted","CI_APPLE_RUNNER_LABEL":""},clear=True):
                self.assertEqual(preflight._distribution_admission(),Path(td))
            for key,value,check in (("GITHUB_REPOSITORY","Other/repo","repository"),("RUNNER_OS","Linux","runner_os"),
                    ("RUNNER_ENVIRONMENT","other","runner_environment"),("CI_APPLE_RUNNER_LABEL","other-mac","runner_label")):
                with patch.dict(preflight.os.environ,{**base,key:value},clear=True),self.assertRaises(RuntimeError) as ctx:
                    preflight._distribution_admission()
                self.assertIn(check,str(ctx.exception))

    def test_the_optional_development_identity_is_imported_into_the_run_keychain(self):
        inventory=f'1) {SIGNING_CERT_FINGERPRINT} "Apple Development: Owner (ABCDE12345)"\n1 valid identities found\n'.encode()
        with tempfile.TemporaryDirectory() as td:
            p=preflight.Preflight(Path(td))
            p.root.mkdir()
            p.keychain_password="keychain-password"
            calls=[]
            def command(args,**_kwargs):
                calls.append(args[1])
                return inventory if args[1]=="find-identity" else b""
            with patch.object(preflight,"_call",side_effect=command):
                self.assertTrue(p.import_development(b"\x30"+b"d"*63,"synthetic-password"))
            self.assertEqual(calls,["import","set-key-partition-list","find-identity"])
            self.assertEqual(list(p.root.iterdir()),[],"the p12 is removed")
            with patch.object(preflight,"_call",side_effect=RuntimeError("tool text")):
                self.assertFalse(p.import_development(b"\x30"+b"d"*63,"synthetic-password"))
            self.assertEqual(list(p.root.iterdir()),[])
            self.assertFalse(p.import_development(b"bad","synthetic-password"))

    def test_development_credentials_are_optional_and_leave_the_environment(self):
        with patch.dict(preflight.os.environ,{},clear=True):
            self.assertIsNone(preflight._development_credentials())
        env={"CI_APPLE_DEVELOPMENT_P12_BASE64":"%%%","CI_APPLE_DEVELOPMENT_P12_PASSWORD":"x"}
        with patch.dict(preflight.os.environ,env,clear=True):
            self.assertEqual(preflight._development_credentials(),(b"","x"))
            self.assertEqual(dict(preflight.os.environ),{})

    def test_main_prints_failed_check_name(self):
        output=io.StringIO()
        with patch.dict(preflight.os.environ,{"GITHUB_REPOSITORY":"Other/repo"},clear=True),redirect_stdout(output):
            self.assertEqual(preflight.main(["distribution-setup"]),2)
        self.assertIn("PREFLIGHT_FAILED_CHECK=distribution signing request is not approved: repository",output.getvalue())

    def test_main_prints_os_error_and_exception_type(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env={"GITHUB_REPOSITORY":"StreamScapeTV/ci-workflows","RUNNER_OS":"macOS","RUNNER_ENVIRONMENT":"github-hosted","RUNNER_TEMP":os.path.realpath(temp_dir)}
            self._check_unexpected_errors(env)

    def _check_unexpected_errors(self,env):
        for raised,expected in (
            (PermissionError(13,"Permission denied","/tmp/central-ci.lock"),"PREFLIGHT_FAILED_CHECK=os_error PermissionError errno=13 Permission denied"),
            (ValueError("secret-looking text"),"PREFLIGHT_FAILED_CHECK=ValueError"),
        ):
            output=io.StringIO()
            with patch.dict(preflight.os.environ,env,clear=True),patch.object(preflight,"distribution_setup",side_effect=raised),redirect_stdout(output):
                self.assertEqual(preflight.main(["distribution-setup"]),2)
            self.assertIn(expected,output.getvalue())
            self.assertNotIn("secret-looking text",output.getvalue())
            self.assertNotIn("/tmp/central-ci.lock",output.getvalue())


    def test_the_keychain_is_created_at_its_static_path_without_reading_or_changing_the_user_lists(self):
        calls=[]
        with tempfile.TemporaryDirectory() as td:
            p=preflight.Preflight(Path(td))
            p._secure_root()
            with patch.object(preflight,"_call",side_effect=lambda args,**kw:calls.append(args) or b""):
                p._create_keychain("pw")
            self.assertEqual([a[1] for a in calls],["create-keychain","unlock-keychain","set-keychain-settings"])
            self.assertTrue(all(a[-1]==str(p.keychain) for a in calls))
            self.assertEqual(p.keychain.name,"signing.keychain-db")

    def test_distribution_setup_exports_the_keychain_to_later_steps(self):
        with tempfile.TemporaryDirectory() as td:
            env_file=Path(td)/"github-env"
            temp=Path(td)/"temp"
            temp.mkdir()
            seen=[]
            def private_call(args,**kwargs):
                seen.append(args)
                if args[1]=="find-identity":
                    return f'1) {SIGNING_CERT_FINGERPRINT} "Apple Distribution: Synthetic (ABCDE12345)"\n'.encode()
                if args[1]=="find-certificate":
                    return SIGNING_CERT_PEM
                return b""
            env={"CI_APPLE_TEAM_ID":"ABCDE12345","CI_APPLE_DISTRIBUTION_P12_BASE64":base64.b64encode(b"\x30"+b"p"*63).decode(),
                 "CI_APPLE_DISTRIBUTION_P12_PASSWORD":"fake","GITHUB_ENV":str(env_file)}
            with patch.dict(preflight.os.environ,env,clear=True),patch.object(preflight,"_call",side_effect=private_call),\
                    patch.object(preflight.signing,"_imported_certificate_metadata",return_value=("ABCDE12345","01")),\
                    redirect_stdout(io.StringIO()):
                self.assertEqual(preflight.distribution_setup(temp),0)
            exported=dict(line.split("=",1) for line in env_file.read_text().splitlines())
            self.assertEqual(exported["CI_SIGNING_KEYCHAIN"],str(temp/"central-apple-signing-v1"/"signing.keychain-db"))
            self.assertTrue(exported["CI_SIGNING_KEYCHAIN_PASSWORD"])
            signs=[a for a in seen if a[0]=="codesign" and "--force" in a]
            self.assertEqual(signs[0][signs[0].index("--keychain")+1],exported["CI_SIGNING_KEYCHAIN"])
            # The keychain is on the search list before the codesign probe runs.
            listed=[i for i,a in enumerate(seen) if a[:3]==["security","list-keychains","-d"] and "-s" in a]
            self.assertTrue(listed)
            self.assertLess(listed[0],seen.index(signs[0]))

    def test_export_masks_the_keychain_password_and_not_the_path(self):
        with tempfile.TemporaryDirectory() as td:
            env_file=Path(td)/"github-env"
            out=io.StringIO()
            values={"CI_SIGNING_KEYCHAIN":"/run/temp/central-apple-signing-v1/signing.keychain-db",
                    "CI_SIGNING_KEYCHAIN_PASSWORD":"per-run-secret"}
            with patch.dict(preflight.os.environ,{"GITHUB_ENV":str(env_file)}),redirect_stdout(out):
                preflight._export_environment(values)
            self.assertEqual(out.getvalue().splitlines(),["::add-mask::per-run-secret"])
            self.assertIn("CI_SIGNING_KEYCHAIN_PASSWORD=per-run-secret",env_file.read_text())

    def test_main_names_failed_check_for_non_runtime_errors(self):
        out=io.StringIO()
        with patch.object(preflight,"_admission",side_effect=OSError("/secret/path")),redirect_stdout(out):
            self.assertEqual(preflight.main(["run"]),2)
        self.assertIn("PREFLIGHT_FAILED_CHECK=os_error OSError",out.getvalue())
        self.assertNotIn("/secret/path",out.getvalue())

    def test_failed_codesign_probe_names_a_fixed_cause_and_never_prints_provider_text(self):
        import subprocess
        fingerprint=SIGNING_CERT_FINGERPRINT
        name=SIGNING_CERT_NAME
        original="/Users/runner/login.keychain-db"
        cases=(
            ("clang",None,"xcrun: error: invalid active developer path /Users/x/secret","COMPILE_FAILED"),
            ("codesign",None,"/p: errSecInternalComponent private-value","SIGN_INTERNAL_COMPONENT"),
            ("codesign",None,"The specified item could not be found: no identity found","SIGN_NO_IDENTITY"),
            ("codesign",None,"User interaction is not allowed.","SIGN_NEEDS_INTERACTION"),
            ("codesign",None,"something else entirely private-value","SIGN_FAILED"),
            ("codesign","timeout","","SIGN_TIMEOUT"),
        )
        for which,mode,stderr,token in cases:
            with tempfile.TemporaryDirectory() as td:
                root=Path(td)
                pre=preflight.Preflight(root)
                pre._secure_root()
                def fake_run(args,**kwargs):
                    class R: pass
                    r=R(); r.stdout=b""; r.stderr=b""; r.returncode=0
                    if args[:2]==["security","list-keychains"] and len(args)==4:
                        r.stdout=f'"{original}"\n'.encode()
                    elif args[:2]==["security","default-keychain"] and len(args)==4:
                        r.stdout=f'"{original}"\n'.encode()
                    elif args[:2]==["security","create-keychain"]:
                        Path(args[-1]).write_bytes(b"keychain")
                    elif args[:2]==["security","delete-keychain"]:
                        Path(args[-1]).unlink()
                    elif args[:3]==["security","find-identity","-p"] or args[:3]==["security","find-identity","-v"]:
                        r.stdout=(f'  1) {fingerprint} "{name}"\n1 valid identity found\n').encode()
                    elif args[:2]==["security","find-certificate"]:
                        r.stdout=SIGNING_CERT_PEM
                    elif args[:2]==["xcrun","clang"]:
                        Path(args[-1]).write_bytes(b"mach-o")
                        if which=="clang":
                            r.returncode=1; r.stderr=stderr.encode()
                    elif args[:2]==["codesign","--force"] and which=="codesign":
                        if mode=="timeout":
                            raise subprocess.TimeoutExpired(args,45)
                        r.returncode=1; r.stderr=stderr.encode()
                    return r
                with patch.object(preflight.subprocess,"run",side_effect=fake_run):
                    with self.assertRaises(preflight.PreflightFailure) as caught:
                        pre._p12("ABCDE12345",b"\x30"+b"a"*63,"private-password")
                    pre.cleanup()
                self.assertEqual((caught.exception.stage,caught.exception.code),("CODESIGN",token))
                self.assertNotIn("secret",str(caught.exception)); self.assertNotIn("private-value",str(caught.exception))
                self.assertNotIn("private-value",repr(pre.status))
        self.assertTrue({"COMPILE_FAILED","SIGN_INTERNAL_COMPONENT","SIGN_NO_IDENTITY","SIGN_NEEDS_INTERACTION","SIGN_TIMEOUT"}<=preflight.SAFE_RESULTS)


if __name__=="__main__":
    unittest.main()
