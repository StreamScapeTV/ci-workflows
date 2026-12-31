#!/usr/bin/env python3
"""The standard secret names of ci.yaml (ci_yaml.py, Agent State NS-45.3): which kind, target and stage needs each."""
from __future__ import annotations


class CiYamlError(Exception):
    pass


APPLE = ("ios", "macos", "tvos")
# Standard name -> [(kinds, targets, where)] of the release stage that needs it; None means every one.
# A kind is the project's ci_kind; a target is the product target of a flutter job (none given means android).
STORE = [(("flutter",), APPLE, None), (("xcode",), None, None)]
PLAY = [(("flutter",), ("android",), None), (("gradle",), None, None)]
UPLOAD_KEY = [(("flutter",), ("android",), None)]
REGISTRY = [(("flutter",), ("windows", "linux"), None), (("node", "python", "dotnet"), None, None)]
CLOUDFLARE = [(("flutter",), ("web",), None)]
# Debug symbols of a store build (publish/sentry-symbols.sh).
SENTRY = [(("flutter",), ("ios", "macos", "android"), None), (("xcode",), None, None)]
DOCKERHUB = [(("node", "python", "dotnet"), None, None)]
GOOGLE_SERVICES = [(("flutter",), ("android",), None)]
# Signing certificates: GitHub's runners only, a Mac has its own keychain.
P12 = [(("flutter",), ("ios", "macos"), "github")]
INSTALLER = [(("flutter",), ("macos",), "github")]
RELEASE = {
    "APP_STORE_CONNECT_KEY_ID": STORE, "APP_STORE_CONNECT_ISSUER_ID": STORE,
    "APP_STORE_CONNECT_API_KEY_P8_BASE64": STORE, "APPLE_TEAM_ID": STORE,
    "APPLE_DISTRIBUTION_P12_BASE64": P12, "APPLE_DISTRIBUTION_P12_PASSWORD": P12,
    "APPLE_DEVELOPMENT_P12_BASE64": P12, "APPLE_DEVELOPMENT_P12_PASSWORD": P12,
    "APPLE_INSTALLER_P12_BASE64": INSTALLER, "APPLE_INSTALLER_P12_PASSWORD": INSTALLER,
    "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64": PLAY,
    "ANDROID_PLAY_UPLOAD_KEYSTORE_BASE64": UPLOAD_KEY, "ANDROID_PLAY_UPLOAD_KEYSTORE_PASSWORD": UPLOAD_KEY,
    "ANDROID_PLAY_UPLOAD_KEY_ALIAS": UPLOAD_KEY, "ANDROID_PLAY_UPLOAD_KEY_PASSWORD": UPLOAD_KEY,
    "REVENUECAT_IOS_KEY": [(("flutter",), APPLE, None), (("xcode",), None, None)],
    "REVENUECAT_ANDROID_KEY": PLAY,
    "REGISTRY_USERNAME": REGISTRY, "REGISTRY_WRITE_TOKEN": REGISTRY,
    "CLOUDFLARE_API_TOKEN": CLOUDFLARE, "CLOUDFLARE_ACCOUNT_ID": CLOUDFLARE,
    "DOCKERHUB_USERNAME": DOCKERHUB, "DOCKERHUB_READ_TOKEN": DOCKERHUB,
    "ANDROID_GOOGLE_SERVICES_JSON_BASE64": GOOGLE_SERVICES,
    "SENTRY_AUTH_TOKEN": SENTRY,
}
# What can upload to a store or to Sentry: a release hook and a release check never get these (NS-50.15, NS-50.16).
STORE_CREDENTIALS = ("APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_ISSUER_ID", "APP_STORE_CONNECT_API_KEY_P8_BASE64",
                     "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON_BASE64", "SENTRY_AUTH_TOKEN")
# A mapped one that is empty fails nothing.
OPTIONAL = ("SENTRY_AUTH_TOKEN",)
TEST = ("DIRECTUS_LICENSE_KEY",)
STANDARD = frozenset(RELEASE) | frozenset(TEST)
# The one list of standard names whose value is built INTO a flutter app, and for which targets: only when ci.yaml maps
# the name does flutter/release.sh pass it as --dart-define (unmapped, no app gets another app's key).
BUILT_IN = {"REVENUECAT_ANDROID_KEY": ("android",), "REVENUECAT_IOS_KEY": ("ios", "macos")}
# Secrets that only serve CI itself (source app, tailnet, log transport, Agent State, cluster access): never for a job.
CI_ONLY_PREFIXES = ("SOURCE_APP_", "TS_OAUTH_", "S3_", "AGENT_STATE_", "GITHUB_", "ACTIONS_", "CF_ACCESS_",
                    "CLUSTER_INSPECTOR_", "MIRROR_")
CI_ONLY_NAMES = ("LOKI_ENDPOINT", "PROMETHEUS_ENDPOINT")


def needed(name: str, kind: str, stage: str, target: str, github: bool) -> bool:
    """Whether this stage and target need the standard name. A job without a ci_kind (kind '') may need any."""
    if stage == "test":
        return name in TEST
    if stage not in ("release", "release-check") or (stage == "release-check" and name in STORE_CREDENTIALS):
        return False
    target = target or ("android" if kind == "flutter" else "")
    for kinds, targets, where in RELEASE.get(name, ()):
        if where == "github" and not github:
            continue
        if kind and kind not in kinds:
            continue
        if not targets or not target or target in targets:
            return True
    return False
