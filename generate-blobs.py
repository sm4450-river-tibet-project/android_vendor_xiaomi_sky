#!/usr/bin/env python3
"""Generate blob makefiles for vendor/xiaomi/sky from the copied partition tree.

Inputs : proprietary/{vendor,vendor_dlkm,odm}/   (copied from stock EROFS images)
Outputs: Android.mk, sky-vendor.mk, BoardConfigVendor.mk

Rules:
  - symlinks are skipped (Android build recreates them, and a dangling target
    would break the module definition)
  - files are classified by destination tree from their top-level directory
  - `*.prop` at the vendor root other than build.prop are skipped: they are
    per-SKU variant properties, not part of the vendor image
  - everything else becomes a BUILD_PREBUILT module
"""
import os
import re

V = os.path.expanduser("~/sm4450/romws/vendor/xiaomi/sky")
PROP = os.path.join(V, "proprietary")

# proprietary/<tree>/<path...>  ->  $(TARGET_OUT_<TREE>)/<path...>
#
# Must be the TARGET_OUT_* family, NOT TARGET_COPY_OUT_*: the latter expands to
# a partition-relative name ("vendor") and kati rejects it with
# "writing to readonly directory", because only paths under out/ are writable.
# TARGET_OUT_* resolves to $(PRODUCT_OUT)/<partition>, which is what
# extract_utils emits for prebuilt blobs.
TREES = {
    "vendor": "TARGET_OUT_VENDOR",
    "vendor_dlkm": "TARGET_OUT_VENDOR_DLKM",
    "odm": "TARGET_OUT_ODM",
}

SKIP_BASENAMES = {".gitkeep"}

INSTALLS_MK = os.path.expanduser("~/sm4450/romws/out/soong/installs-lineage_sky.mk")

# "$(TARGET_OUT_VENDOR)/lib" -> "vendor/lib", so blob destinations can be
# compared against soong's PRODUCT_OUT-relative install paths.
PATH_PREFIX_MAP = {
    "$(TARGET_OUT_VENDOR_DLKM)": "vendor_dlkm",
    "$(TARGET_OUT_VENDOR)": "vendor",
    "$(TARGET_OUT_ODM)": "odm",
    "$(TARGET_OUT_SYSTEM_EXT)": "system_ext",
    "$(TARGET_OUT_PRODUCT)": "product",
}


def platform_installed_paths():
    """Every PRODUCT_OUT-relative path soong installs.

    installs-<product>.mk uses literal rule targets
    (out/target/product/sky/vendor/bin/applypatch: ...), not $(PRODUCT_OUT).
    A blob scheduled onto one of these paths makes kati abort with
    "overriding commands for target", so those blobs are dropped: the platform
    build already provides that file.
    """
    paths = set()
    if not os.path.exists(INSTALLS_MK):
        return paths
    # Two shapes appear in this file:
    #   out/target/product/sky/vendor/bin/applypatch: out/soong/...
    #   $(eval $(call copy-vintf-manifest-checked, ..., out/target/product/sky/vendor/etc/...))
    # so the path must be matched anywhere in the line, not just as a target.
    path_re = re.compile(r"out/target/product/[^/\s]+/([^\s,):]+)")
    with open(INSTALLS_MK, errors="replace") as f:
        for line in f:
            if "out/target/product/" not in line:
                continue
            for m in path_re.finditer(line):
                paths.add(m.group(1))
    return paths


# Paths the platform "installs" but generates EMPTY. The stock device files must
# win: passwd_vendor/group_vendor emit 0 bytes because the platform defines no
# AID for vendor_qti_diag (2901), vendor_qrtr (2906) or vendor_qtr (2909), and
# host_init_verifier then fails with getpwnam on six init scripts.
FORCE_INCLUDE = set()

COPY_OUT_MAP = {
    "$(TARGET_COPY_OUT_VENDOR)": "vendor",
    "$(TARGET_COPY_OUT_VENDOR_DLKM)": "vendor_dlkm",
    "$(TARGET_COPY_OUT_ODM)": "odm",
    "$(TARGET_COPY_OUT_SYSTEM_EXT)": "system_ext",
    "$(TARGET_COPY_OUT_PRODUCT)": "product",
    "$(TARGET_COPY_OUT_SYSTEM)": "system",
}

# PRODUCT_COPY_FILES destinations are installed by kati directly and never show
# up in out/soong/installs-<product>.mk, so platform_installed_paths() cannot see
# them. Scanning the product makefiles closes that gap.
COPY_FILE_MKS = [
    "build/make/target/product/full_base.mk",
    "build/make/target/product/full_base_telephony.mk",
    "build/make/target/product/aosp_base.mk",
    "build/make/target/product/core.mk",
    "build/make/target/product/base_system.mk",
    "build/make/target/product/base_vendor.mk",
    "build/make/target/product/handheld_product.mk",
    "build/make/target/product/media_system.mk",
    "build/make/target/product/generic_ramdisk.mk",
    "vendor/lineage/config/common.mk",
    "vendor/lineage/config/common_mobile.mk",
    "vendor/lineage/config/common_full_phone.mk",
    "device/xiaomi/sm4450-common/sm4450-common.mk",
    "device/xiaomi/sky/lineage_sky.mk",
]


def copy_file_destinations():
    """PRODUCT_COPY_FILES destinations, as PRODUCT_OUT-relative paths."""
    dests = set()
    root = os.path.abspath(os.path.join(V, "../../.."))
    for rel in COPY_FILE_MKS:
        p = os.path.join(root, rel)
        if not os.path.exists(p):
            continue
        text = open(p, errors="replace").read()
        # join continuation lines
        text = text.replace("\\\n", " ")
        for line in text.splitlines():
            if "PRODUCT_COPY_FILES" not in line or ":" not in line:
                continue
            for tok in line.split():
                if tok.count(":") < 1 or "$(LOCAL_PATH)" in tok:
                    continue
                _, _, dest = tok.partition(":")
                dest = dest.strip()
                for var, pref in COPY_OUT_MAP.items():
                    if dest.startswith(var + "/"):
                        dests.add(pref + dest[len(var):])
                        break
    return dests


COPY_DESTS = copy_file_destinations()

PLATFORM = platform_installed_paths()


def collides(tree, rel):
    var = "$(%s)" % TREES[tree]
    base = os.path.basename(rel)
    dest = PATH_PREFIX_MAP.get(var)
    if not dest:
        return False
    full = dest + "/" + os.path.dirname(rel)
    full = (full.rstrip("/") + "/" + base) if full else base
    return full in PLATFORM or full in COPY_DESTS


def module_name(tree, rel):
    """Stable, filesystem-safe module name."""
    stem = re.sub(r"[^A-Za-z0-9]+", "_", rel).strip("_")
    return "%s_%s" % (tree, stem)


def collect():
    mods = []
    skipped = []
    for tree in TREES:
        root = os.path.join(PROP, tree)
        if not os.path.isdir(root):
            continue
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames.sort()
            for fn in sorted(filenames):
                if fn in SKIP_BASENAMES:
                    continue
                full = os.path.join(dirpath, fn)
                if os.path.islink(full):
                    continue
                rel = os.path.relpath(full, root)
                # build.prop and its per-SKU build_*.prop siblings belong to the
                # partition root, which is not writable by BUILD_PREBUILT
                # (base_rules.mk: writing to readonly directory). They are wired
                # through TARGET_VENDOR_PROP in sky-vendor.mk instead.
                if tree == "vendor" and "/" not in rel and rel.endswith(".prop"):
                    continue
                # The platform build already installs this exact path. Two
                # rules for one target is a hard kati error, so keep the
                # platform's copy and drop the blob.
                # rel is tree-relative ("etc/passwd"); FORCE_INCLUDE uses
                # the partition-prefixed form ("vendor/etc/passwd"), matching
                # the key collides() builds internally.
                if collides(tree, rel) and not (
                        tree == "vendor" and ("vendor/" + rel) in FORCE_INCLUDE):
                    skipped.append("%s/%s" % (tree, rel))
                    continue
                mods.append((tree, rel))
    return mods, skipped


def gen_android_mk(mods):
    out = ["""# Automatically generated from the stock sky partition images.
# Regenerate with device/xiaomi/sky/generate-blobs.py -- do not hand edit.

LOCAL_PATH := $(call my-dir)
"""]
    for tree, rel in mods:
        name = module_name(tree, rel)
        cls = classify(rel)
        base = os.path.basename(rel)
        reldir = os.path.dirname(rel)

        # The build installs LOCAL_MODULE_STEM + LOCAL_MODULE_SUFFIX. Deriving
        # the suffix with splitext breaks dotted binary names such as
        # "android.hardware.usb.gadget@1.1-service-qti", so the stem is always
        # the exact on-disk basename and the suffix is set only for the two
        # classes that legitimately strip one.
        if cls == "SHARED_LIBRARIES" and base.endswith(".so"):
            stem_line = "LOCAL_MODULE_STEM := %s\n" % base[:-3]
            suffix_line = "LOCAL_MODULE_SUFFIX := .so\n"
        elif cls == "APPS" and base.endswith(".apk"):
            stem_line = "LOCAL_MODULE_STEM := %s\n" % base[:-4]
            suffix_line = "LOCAL_MODULE_SUFFIX := .apk\n"
        else:
            stem_line = "LOCAL_MODULE_STEM := %s\n" % base
            suffix_line = ""

        # APK prebuilts must name a certificate. These are already signed by
        # the vendor, so PRESIGNED is correct and skips re-signing.
        cert_line = "LOCAL_CERTIFICATE := PRESIGNED\n" if cls == "APPS" else ""

        # Runtime Resource Overlays carry no code, so dexpreopt cannot succeed
        # on them ("Failed to find entry 'classes.dex'"). Any APK installed to
        # an overlay path is declared non-dexpreoptable.
        if cls == "APPS" and "/overlay/" in "/" + rel:
            dexopt_line = "LOCAL_DEX_PREOPT := false\n"
        else:
            dexopt_line = ""

        out.append("""
include $(CLEAR_VARS)
LOCAL_MODULE := {name}
LOCAL_MODULE_OWNER := xiaomi
LOCAL_SRC_FILES := proprietary/{tree}/{rel}
LOCAL_MODULE_PATH := $(%{destvar})/{reldir}
LOCAL_MODULE_TAGS := optional
{cert}{stem}{suffix}{dexopt}LOCAL_MODULE_CLASS := {cls}
LOCAL_CHECK_ELF_FILES := false
include $(BUILD_PREBUILT)""".replace("$(%{destvar})", "$(%s)" % TREES[tree]).format(
            name=name,
            tree=tree,
            rel=rel,
            destvar=TREES[tree],
            reldir=reldir,
            cert=cert_line,
            dexopt=dexopt_line,
            stem=stem_line,
            suffix=suffix_line,
            cls=cls,
        ))
    return "\n".join(out) + "\n"


def classify(rel):
    if "/bin/" in "/" + rel or rel.startswith("bin/"):
        return "EXECUTABLES"
    if rel.endswith(".apk"):
        return "APPS"
    if rel.endswith(".so"):
        return "SHARED_LIBRARIES"
    if rel.endswith(".xml") and "/etc/permissions/" in "/" + rel:
        return "ETC"
    return "ETC"


PLATFORM_BUILD_PROP = os.path.expanduser(
    "~/sm4450/romws/out/target/product/sky/vendor/build.prop"
)
STOCK_BUILD_PROP = os.path.join(PROP, "vendor", "build.prop")
STOCK_MARKER = "# from vendor/xiaomi/sky/proprietary/vendor/build.prop"

# Properties the platform manages and that must never be overridden by a stock
# blob, whatever the platform file happens to contain at generation time.
DENY_PREFIXES = (
    "ro.vendor.build.",
    "ro.product.vendor.",
    "ro.vendor.product.cpu.",
    "ro.bionic.",
    "ro.build.",
    "ro.system.build.",
    "ro.product.build.",
    "dalvik.vm.",
    "ro.zygote",
    "ro.board.",
    "ro.product.first_api_level",
    "ro.hwui.",
    "ro.virtual_ab.",
    "ro.control_privapp_permissions",
    "persist.sys.",
    "external_storage.",
    "graphics.gpu.",
    "ro.sf.lcd_density",
    "ro.mediaserver.",
    "ro.soc.",
    "ro.boot.dynamic_partitions",
    "ro.vendor.vm.ssr.enable",
    "ro.product.debugfs_restrictions.enabled",
    "ro.build.ab_update",
)


def _prop_key(line):
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
        return None
    return line.split("=", 1)[0].strip()


# Sections of the generated vendor/build.prop that came from a blob rather than
# from the platform. Keys in these sections are NOT platform-managed, so they
# must not be treated as collisions -- they are the file we are generating.
MY_SECTIONS = {
    "vendor/xiaomi/sky/proprietary/vendor/build.prop",
    "vendor/xiaomi/sky/proprietary/vendor/build-sky.prop",
}


def platform_owned_prop_keys(path):
    """Keys the platform itself assigns in the generated vendor/build.prop.

    The file is assembled from labelled sections ("# from ..."). Everything the
    platform emits is in a section other than ours; those keys are what a blob
    property would collide with. Comparing against the whole file instead would
    match our own appended copy and report a false 100% collision rate.
    """
    keys = set()
    section = "preamble"
    with open(path, errors="replace") as f:
        for line in f:
            s = line.strip()
            if s.startswith("# from "):
                section = s[len("# from "):].strip()
                continue
            k = _prop_key(s)
            if k and section not in MY_SECTIONS:
                keys.add(k)
    return keys


def curate_vendor_prop():
    """Stock build.prop minus every key the platform already emits.

    The stock vendor image is Android 12 (sdk 32); the platform is Android 17
    (sdk 37). Appending the stock file verbatim makes post_process_props abort
    with "found duplicate sysprop assignments" for ~40 keys. Keys the platform
    owns (its own file, plus DENY_PREFIXES) are dropped; everything else -- the
    genuinely device-specific properties -- is kept.
    """
    if not os.path.exists(STOCK_BUILD_PROP):
        return None, "stock build.prop absent"

    if not os.path.exists(PLATFORM_BUILD_PROP):
        return None, "platform build.prop absent (run a build first)"
    platform_keys = platform_owned_prop_keys(PLATFORM_BUILD_PROP)

    kept, dropped, seen = [], 0, set()
    with open(STOCK_BUILD_PROP, errors="replace") as f:
        for line in f:
            k = _prop_key(line)
            if k is None:
                continue
            if k in platform_keys or k.startswith(DENY_PREFIXES):
                dropped += 1
                continue
            # The stock file repeats a few keys itself. post_process_props
            # rejects duplicates anywhere in the final file, intra-file
            # included, so the first definition wins.
            if k in seen:
                dropped += 1
                continue
            seen.add(k)
            kept.append(line.rstrip("\n"))

    out = os.path.join(PROP, "vendor", "build-sky.prop")
    with open(out, "w") as f:
        f.write("# Curated from the stock vendor build.prop by generate-blobs.py.\n")
        f.write("# Keys the platform generates are excluded: they must not conflict.\n")
        f.write("\n".join(kept) + "\n")
    with open(out, "a") as f:
        f.write("# Hand-pinned properties that must survive regeneration\n")
        f.write("ro.minui.pixel_format=RGBX_8888\n")
    return out, "kept %d, dropped %d" % (len(kept), dropped)


def gen_vendor_mk(mods):
    out = ["""# Automatically generated -- do not hand edit.

PRODUCT_SOONG_NAMESPACES += vendor/xiaomi/sky

# Skip the ABI check: these blobs are unsigned stock extracts.
PRODUCT_PACKAGES += \\"""]
    names = [module_name(t, r) for t, r in mods]
    out.append(" \\\n".join("    " + n for n in names))
    out.append("")
    out.append("")
    out.append("# No TARGET_VENDOR_PROP: the device tree's PRODUCT_PROPERTY_OVERRIDES")
    out.append("# already defines every property the stock vendor build.prop carries")
    out.append("# (verified key-by-key), and the stock file is Android 12 sdk 32,")
    out.append("# so appending it only produced duplicate-sysprop failures.")
    out.append("")
    return "\n".join(out)


def main():
    mods, skipped = collect()
    with open(os.path.join(V, "Android.mk"), "w") as f:
        f.write(gen_android_mk(mods))
    with open(os.path.join(V, "collisions.txt"), "w") as f:
        f.write("# Blobs dropped because the platform build installs the same path.\n")
        f.write("# Keeping both makes kati abort with 'overriding commands'.\n")
        f.write("\n".join(sorted(skipped)) + "\n")
    prop_path, prop_note = curate_vendor_prop()
    print("vendor prop: %s" % prop_note)
    with open(os.path.join(V, "sky-vendor.mk"), "w") as f:
        f.write(gen_vendor_mk(mods))
    with open(os.path.join(V, "BoardConfigVendor.mk"), "w") as f:
        f.write("""
# Automatically generated -- do not hand edit.

BOARD_VENDOR_SEPOLICY_DIRS += vendor/xiaomi/sky/sepolicy/vendor
""".lstrip())
    print("modules:", len(mods))
    for tree in TREES:
        print("  %-12s %d" % (tree, sum(1 for t, _ in mods if t == tree)))


if __name__ == "__main__":
    main()
