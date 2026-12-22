#!/usr/bin/env python3
"""Offline validator for a generated prebuilt Android.mk blob tree.

Checks, without invoking kati/soong:
  1. duplicate LOCAL_MODULE names
  2. APPS without LOCAL_CERTIFICATE
  3. ETC/other class with no LOCAL_MODULE_PATH
  4. LOCAL_MODULE_PATH resolving to a partition root (kati: "writing to
     readonly directory")
  5. LOCAL_SRC_FILES pointing at a file that does not exist
  6. LOCAL_MODULE_STEM already carrying LOCAL_MODULE_SUFFIX
  7. SHARED_LIBRARIES / EXECUTABLES missing a stem

Exit 1 and print every finding at once, so one run replaces N build cycles.
"""
import os
import re
import sys

ROOT = os.path.expanduser("~/sm4450/romws/vendor/xiaomi/sky")
ANDROID_MK = os.path.join(ROOT, "Android.mk")

# Any module path that resolves to a partition root is rejected by kati with
# "writing to readonly directory" -- only paths under out/ are writable. Both
# families are listed so a regression in either is caught offline.
PARTITION_ROOTS = {
    "$(TARGET_COPY_OUT_VENDOR)",
    "$(TARGET_COPY_OUT_VENDOR_DLKM)",
    "$(TARGET_COPY_OUT_ODM)",
    "$(TARGET_COPY_OUT_SYSTEM_EXT)",
    "$(TARGET_COPY_OUT_PRODUCT)",
    "$(TARGET_OUT_VENDOR)",
    "$(TARGET_OUT_VENDOR_DLKM)",
    "$(TARGET_OUT_ODM)",
    "$(TARGET_OUT_SYSTEM_EXT)",
    "$(TARGET_OUT_PRODUCT)",
}

# The only acceptable module-path prefix: something under PRODUCT_OUT.
REQUIRED_PREFIX = ("$(TARGET_OUT_VENDOR)", "$(TARGET_OUT_VENDOR_DLKM)", "$(TARGET_OUT_ODM)")


def parse_blocks(path):
    """Split Android.mk into per-module dicts."""
    with open(path) as f:
        text = f.read()
    blocks = []
    cur = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("include $(CLEAR_VARS)"):
            cur = {}
            continue
        if line.startswith("include $(BUILD_PREBUILT)"):
            if cur is not None:
                blocks.append(cur)
            cur = None
            continue
        if cur is None:
            continue
        m = re.match(r"(LOCAL_[A-Z_]+)\s*:=\s*(.*)$", line)
        if m:
            cur[m.group(1)] = m.group(2).strip()
    return blocks


INSTALLS_MK = os.path.expanduser(
    "~/sm4450/romws/out/soong/installs-lineage_sky.mk"
)

# "$(TARGET_OUT_VENDOR)/lib" -> "vendor/lib", so blob paths can be compared
# against soong's PRODUCT_OUT-relative install paths.
PATH_PREFIX_MAP = {
    "$(TARGET_OUT_VENDOR_DLKM)": "vendor_dlkm",
    "$(TARGET_OUT_VENDOR)": "vendor",
    "$(TARGET_OUT_ODM)": "odm",
    "$(TARGET_OUT_SYSTEM_EXT)": "system_ext",
    "$(TARGET_OUT_PRODUCT)": "product",
    "$(TARGET_OUT)": "system",
}


def platform_installed_paths():
    """Every PRODUCT_OUT-relative path soong installs, from installs-<product>.mk.

    The file uses literal rule targets, e.g.
        out/target/product/sky/vendor/bin/applypatch: ...
    (not $(PRODUCT_OUT)), so match that form directly.
    """
    paths = set()
    if not os.path.exists(INSTALLS_MK):
        return None
    # Two shapes appear in this file:
    #   out/target/product/sky/vendor/bin/applypatch: out/soong/...
    #   $(eval $(call copy-vintf-manifest-checked, ..., out/target/product/sky/vendor/etc/...))
    # so match the path anywhere in the line, not only as a rule target.
    path_re = re.compile(r"out/target/product/[^/\s]+/([^\s,):]+)")
    with open(INSTALLS_MK, errors="replace") as f:
        for line in f:
            if "out/target/product/" not in line:
                continue
            for m in path_re.finditer(line):
                paths.add(m.group(1))
    return paths


def check_platform_collisions(blocks, _seen):
    out = []
    platform = platform_installed_paths()
    if platform is None:
        return ["WARN  installs-lineage_sky.mk absent; collision check skipped"]

    hits = 0
    for b in blocks:
        path = b.get("LOCAL_MODULE_PATH", "")
        stem = b.get("LOCAL_MODULE_STEM", "")
        suffix = b.get("LOCAL_MODULE_SUFFIX", "")
        if not path or not stem:
            continue
        rel = None
        for var, pref in PATH_PREFIX_MAP.items():
            if path.startswith(var):
                rel = pref + path[len(var):] + "/" + stem + suffix
                break
        if rel and rel in platform:
            hits += 1
            if hits <= 25:
                out.append(
                    "COLL  %s -> %s already installed by the platform"
                    % (b.get("LOCAL_MODULE", "?"), rel)
                )
    if hits > 25:
        out.append("COLL  ... %d collisions total" % hits)
    print("platform installed paths: %d" % len(platform))
    return out


def main():
    if not os.path.exists(ANDROID_MK):
        print("FATAL: %s missing" % ANDROID_MK)
        return 1

    blocks = parse_blocks(ANDROID_MK)
    findings = []
    seen = {}

    for b in blocks:
        name = b.get("LOCAL_MODULE", "<unnamed>")
        cls = b.get("LOCAL_MODULE_CLASS", "")
        src = b.get("LOCAL_SRC_FILES", "")
        path = b.get("LOCAL_MODULE_PATH", "")
        stem = b.get("LOCAL_MODULE_STEM", "")
        suffix = b.get("LOCAL_MODULE_SUFFIX", "")

        if name in seen:
            findings.append("DUP   %s (also at block %d)" % (name, seen[name]))
        else:
            seen[name] = len(seen)

        if cls == "APPS" and not b.get("LOCAL_CERTIFICATE"):
            findings.append("CERT  %s: APPS with no LOCAL_CERTIFICATE" % name)

        if not path:
            findings.append("PATH  %s: no LOCAL_MODULE_PATH (class %s)" % (name, cls))
        elif path in PARTITION_ROOTS:
            findings.append(
                "ROOT  %s: writes to partition root %s (kati readonly)" % (name, path)
            )
        elif not path.startswith(REQUIRED_PREFIX):
            findings.append(
                "PREFIX %s: %s is not under PRODUCT_OUT (kati readonly)" % (name, path)
            )

        if not src:
            findings.append("SRC   %s: no LOCAL_SRC_FILES" % name)
        else:
            full = os.path.join(ROOT, src)
            if not os.path.exists(full):
                findings.append("MISS  %s: source absent %s" % (name, src))

        if cls in ("SHARED_LIBRARIES", "EXECUTABLES", "APPS") and not stem:
            findings.append("STEM  %s: class %s with no LOCAL_MODULE_STEM" % (name, cls))

        if stem and suffix and stem.endswith(suffix):
            findings.append(
                "SUF   %s: stem %r already ends with suffix %r" % (name, stem, suffix)
            )

    # --- platform path collisions --------------------------------------
    # soong emits every path the platform itself installs into
    # out/soong/installs-<product>.mk. A blob scheduled to the same absolute
    # path makes kati fail with "overriding commands for target". Checking the
    # sets offline turns that from one-error-per-build into a single list.
    findings.extend(check_platform_collisions(blocks, seen))

    # --- cross-check sky-vendor.mk against Android.mk -------------------
    # A name in PRODUCT_PACKAGES with no matching module is a soong error, and
    # it is invisible until the build reaches that package.
    vendor_mk = os.path.join(ROOT, "sky-vendor.mk")
    if os.path.exists(vendor_mk):
        with open(vendor_mk) as f:
            vtext = f.read()
        listed = set(
            re.findall(r"^\s+([A-Za-z0-9_@.\-]+)\s*\\?$", vtext, re.MULTILINE)
        )
        listed = {n for n in listed if not n.startswith("#")}
        declared = set(seen)
        missing_mod = sorted(listed - declared)
        unlisted = sorted(declared - listed)
        for n in missing_mod[:20]:
            findings.append("VMK   %s in sky-vendor.mk but no module in Android.mk" % n)
        for n in unlisted[:20]:
            findings.append("VMK   %s has a module but is absent from sky-vendor.mk" % n)
        print("sky-vendor.mk names: %d, Android.mk modules: %d" % (len(listed), len(declared)))

    # --- name sanity ----------------------------------------------------
    for n in seen:
        if len(n) > 120:
            findings.append("NAME  %s: %d chars" % (n[:40] + "...", len(n)))
        if re.search(r"[^A-Za-z0-9_@.\-]", n):
            findings.append("NAME  %s: illegal character" % n)

    print("blocks parsed: %d" % len(blocks))
    if not findings:
        print("VALID: no kati-shape problems found")
        return 0

    print("FINDINGS: %d" % len(findings))
    for f in findings[:60]:
        print("  " + f)
    if len(findings) > 60:
        print("  ... %d more" % (len(findings) - 60))
    return 1


if __name__ == "__main__":
    sys.exit(main())
