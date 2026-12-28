"""Tests of fold_overlays.py: what the framework's static overlays say, written into framework-res."""
import io
import importlib.util
import struct
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fold_overlays  # noqa: E402

SPEC = importlib.util.spec_from_file_location("make_image", HERE / "make-image.py")
make_image = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(make_image)

STRING, INTEGER, BOOLEAN, REFERENCE = 0x03, 0x10, 0x12, 0x01
ANY = b""
WIDE = struct.pack("<26xH", 900)  # sw900dp, without the size a configuration begins with
DENSE = struct.pack("<10xH", 320)


def pool(strings):
    """A string pool, in UTF-8."""
    offsets, data = [], b""
    for text in strings:
        encoded = text.encode()
        offsets.append(len(data))
        data += bytes([len(text), len(encoded)]) + encoded + b"\0"
    data += b"\0" * (-len(data) % 4)
    start = 28 + 4 * len(strings)
    return struct.pack("<HHIIIIII", 1, 28, start + len(data), len(strings), 0, 0x100, start, 0) + struct.pack(
        f"<{len(strings)}I", *offsets) + data


def table(package, resources):
    """A resource table: `resources` is {type: {name: {configuration: value}}}, where a value is a type and a
    number or a text, or a parent and a list of (name, type, number) for a bag."""
    texts, names, chunks = [], [], b""

    def value(kind, data):
        if kind == STRING:
            texts.append(data)
            data = len(texts) - 1
        return struct.pack("<HBBI", 8, 0, kind, data)

    for type_id, entries in enumerate(resources.values(), 1):
        configs = sorted({config for values in entries.values() for config in values})
        chunks += struct.pack("<HHIBBHI", 0x0202, 16, 16 + 4 * len(entries), type_id, 0, 0, len(entries))
        chunks += b"\0\0\0\0" * len(entries)
        for config in configs:
            offsets, data = [], b""
            for name, values in entries.items():
                if name not in names:
                    names.append(name)
                if config not in values:
                    offsets.append(0xFFFFFFFF)
                    continue
                offsets.append(len(data))
                first, second = values[config]
                if isinstance(second, list):
                    data += struct.pack("<HHIII", 16, 1, names.index(name), first, len(second))
                    data += b"".join(struct.pack("<I", item) + value(kind, number) for item, kind, number in second)
                else:
                    data += struct.pack("<HHI", 8, 0, names.index(name)) + value(first, second)
            full = struct.pack("<I", 64) + config + b"\0" * (60 - len(config))
            start = 20 + 64 + 4 * len(offsets)
            chunks += struct.pack("<HHIBBHII", 0x0201, 84, start + len(data), type_id, 0, 0, len(offsets), start)
            chunks += full + struct.pack(f"<{len(offsets)}I", *offsets) + data
    types, keys = pool(list(resources)), pool(names)
    body = (struct.pack("<HHII", 0x0200, 288, 288 + len(types) + len(keys) + len(chunks), package) + b"\0" * 256
            + struct.pack("<IIIII", 288, 0, 288 + len(types), 0, 0) + types + keys + chunks)
    strings = pool(texts)
    return struct.pack("<HHII", 2, 12, 12 + len(strings) + len(body), 1) + strings + body


def xml(elements, numbers=()):
    """A compiled XML file of `elements`, each a name and its attributes: {name: (type, number or text)}."""
    strings = []

    def at(text):
        if text not in strings:
            strings.append(text)
        return strings.index(text)

    nodes = b""
    for name, attributes in elements:
        found = b"".join(struct.pack("<IIIHBBI", 0xFFFFFFFF, at(key), 0xFFFFFFFF, 8, 0, kind,
                                     at(data) if kind == STRING else data)
                         for key, (kind, data) in attributes.items())
        nodes += struct.pack("<HHIIIIIHHHHHH", 0x0102, 16, 36 + len(found), 1, 0xFFFFFFFF, 0xFFFFFFFF, at(name),
                             20, 20, len(attributes), 0, 0, 0) + found
    body = pool(strings) + struct.pack(f"<HHI{len(numbers)}I", 0x0180, 8, 8 + 4 * len(numbers), *numbers) + nodes
    return struct.pack("<HHI", 3, 8, 8 + len(body)) + body


def apk(files):
    made = io.BytesIO()
    with zipfile.ZipFile(made, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return made.getvalue()


def overlay(resources, files=None, package="an.overlay", target="android", priority=1, **more):
    attributes = {"targetPackage": (STRING, target), "isStatic": (BOOLEAN, 0xFFFFFFFF), "priority": (INTEGER, priority)}
    attributes.update(more)
    return apk({"AndroidManifest.xml": xml([("manifest", {"package": (STRING, package)}), ("overlay", attributes)]),
                "resources.arsc": table(0x7F, resources), **(files or {})})


FRAMEWORK = {
    "attr": {"color": {ANY: (INTEGER, 0)}, "size": {ANY: (INTEGER, 0)}},
    "integer": {"timeout": {ANY: (INTEGER, 100)}, "users": {ANY: (INTEGER, 1), WIDE: (INTEGER, 2)}},
    "string": {"package": {ANY: (STRING, "")}, "kept": {ANY: (STRING, "as it was")}},
    "style": {"Title": {ANY: (0, [(0x01010000, INTEGER, 5), (0x01010001, INTEGER, 6)])}},
    "xml": {"power": {ANY: (STRING, "res/a.xml")}},
}


def framework(files=None):
    return apk({"AndroidManifest.xml": b"", "res/a.xml": xml([("old", {})]),
                "resources.arsc": table(0x01, FRAMEWORK), **(files or {})})


class FoldTest(unittest.TestCase):
    def folded(self, *overlays):
        overlays = [(f"VENDOR/overlay/{place}.apk", one) for place, one in enumerate(overlays)]
        published = framework()
        folded = fold_overlays.fold(published, overlays)
        self.assertEqual(fold_overlays.folded_problems(published, overlays, folded), [])
        return folded

    def test_nfr4_an_overlay_replaces_a_value_and_leaves_the_others(self):
        found = fold_overlays.values(self.folded(overlay({"integer": {"timeout": {ANY: (INTEGER, 0)}}})))
        self.assertEqual(found["integer", "timeout"], {ANY: (INTEGER, 0)})
        self.assertEqual(found["integer", "users"], {ANY: (INTEGER, 1), WIDE: (INTEGER, 2)})
        self.assertEqual(found["string", "kept"], {ANY: (STRING, "as it was", ())})

    def test_nfr4_a_value_for_a_configuration_goes_beside_those_that_the_overlay_does_not_have(self):
        found = fold_overlays.values(self.folded(overlay(
            {"integer": {"users": {ANY: (INTEGER, 4), DENSE: (INTEGER, 5)}}})))
        self.assertEqual(found["integer", "users"], {ANY: (INTEGER, 4), WIDE: (INTEGER, 2), DENSE: (INTEGER, 5)})

    def test_nfr4_a_later_overlay_is_over_an_earlier_one(self):
        found = fold_overlays.values(self.folded(
            overlay({"integer": {"timeout": {ANY: (INTEGER, 1)}, "users": {ANY: (INTEGER, 7)}}}),
            overlay({"integer": {"timeout": {ANY: (INTEGER, 2)}}})))
        self.assertEqual(found["integer", "timeout"], {ANY: (INTEGER, 2)})
        self.assertEqual(found["integer", "users"][ANY], (INTEGER, 7))

    def test_nfr4_a_style_is_replaced_as_a_whole(self):
        found = fold_overlays.values(self.folded(overlay(
            {"style": {"Title": {ANY: (0, [(0x01010001, STRING, "bold")])}}})))
        self.assertEqual(found["style", "Title"], {ANY: ("bag", 0, ((("attr", "size"), (STRING, "bold", ())),))})

    def test_nfr4_what_only_an_overlay_has_is_no_later_overlays(self):
        # Both have a string "own". The second one's is not over the first one's.
        own = {"string": {"package": {ANY: (REFERENCE, 0x7F010001)}, "own": {ANY: (STRING, "first")}}}
        other = {"string": {"own": {ANY: (STRING, "second")}}}
        found = fold_overlays.values(self.folded(overlay(own), overlay(other)))
        self.assertEqual(found["string", "package"], {ANY: (REFERENCE, ("string", "dsa_overlay0_own"))})
        self.assertEqual(found["string", "dsa_overlay0_own"], {ANY: (STRING, "first", ())})
        self.assertEqual(found["string", "dsa_overlay1_own"], {ANY: (STRING, "second", ())})

    def test_nfr4_a_file_of_an_overlay_leads_to_the_frameworks_resources(self):
        file = xml([("item", {"text": (REFERENCE, 0x7F010000), "size": (INTEGER, 3)})])
        folded = self.folded(overlay({"string": {"package": {ANY: (STRING, "one")}},
                                      "xml": {"power": {ANY: (STRING, "res/b.xml")}}}, {"res/b.xml": file}))
        with zipfile.ZipFile(io.BytesIO(folded)) as z:
            data = z.read("res/dsa_overlay0/b.xml")
            numbers = fold_overlays.Table(z.read("resources.arsc")).ids
        references = [struct.unpack_from("<I", data, place)[0] for place, kind in fold_overlays.xml_values(data)
                      if kind == REFERENCE]
        self.assertEqual(references, [numbers["string", "package"]])
        self.assertEqual(numbers["string", "package"] >> 24, 0x01)

    def test_nfr4_a_table_that_nothing_is_put_into_stays_as_it_is(self):
        made = table(0x01, FRAMEWORK)
        self.assertEqual(fold_overlays.Table(made).bytes(set()), made)

    def test_nfr4_a_resource_that_says_something_else_is_found(self):
        ones = [("VENDOR/overlay/a.apk", overlay({"integer": {"timeout": {ANY: (INTEGER, 0)}}}))]
        published = framework()
        self.assertEqual(fold_overlays.folded_problems(published, ones, fold_overlays.fold(published, [])),
                         ["integer/timeout is not what the overlays make of it"])

    def test_nfr4_a_difference_of_the_configurations_is_marked(self):
        full = [struct.pack("<I", 64) + config + b"\0" * (60 - len(config)) for config in (ANY, WIDE, DENSE)]
        self.assertEqual(fold_overlays.configs_differ(full[:1]), 0)
        self.assertEqual(fold_overlays.configs_differ(full[:2]), 0x2000)
        self.assertEqual(fold_overlays.configs_differ(full), 0x2100)


class StaticOverlaysTest(unittest.TestCase):
    def test_nfr4_only_overlays_of_the_framework_that_are_always_on_are_taken_in_androids_order(self):
        one = {"integer": {"timeout": {ANY: (INTEGER, 0)}}}
        files = {
            "PRODUCT/overlay/a.apk": overlay(one, priority=0),
            "VENDOR/overlay/late.apk": overlay(one, priority=100),
            "VENDOR/overlay/b/early.apk": overlay(one, priority=2),
            "VENDOR/overlay/play.apk": overlay(one, requiredSystemPropertyName=(STRING, "ro.boot.dsa.gapps")),
            "VENDOR/overlay/app.apk": overlay(one, target="com.android.settings"),
            "PRODUCT/overlay/chosen.apk": overlay(one, isStatic=(BOOLEAN, 0)),
            "VENDOR/app/no-overlay.apk": overlay(one),
            "VENDOR/overlay/broken.apk": b"no apk",
        }
        found = [name for name, _ in fold_overlays.static_overlays(list(files), files.get)]
        self.assertEqual(found, ["VENDOR/overlay/b/early.apk", "VENDOR/overlay/late.apk", "PRODUCT/overlay/a.apk"])

    def test_nfr4_an_order_that_a_file_of_the_build_gives_is_not_guessed(self):
        files = {"VENDOR/overlay/a.apk": overlay({"integer": {"timeout": {ANY: (INTEGER, 0)}}}),
                 "VENDOR/overlay/config/config.xml": b"<config/>"}
        with self.assertRaises(ValueError):
            fold_overlays.static_overlays(list(files), files.get)


class ImageTest(unittest.TestCase):
    def test_nfr4_the_image_has_the_overlays_in_framework_res_and_none_beside_it(self):
        ones = {"VENDOR/overlay/cuttlefish.apk": overlay({"integer": {"timeout": {ANY: (INTEGER, 5)}}}),
                "VENDOR/overlay/play.apk": overlay({"integer": {"users": {ANY: (INTEGER, 9)}}},
                                                   requiredSystemPropertyName=(STRING, "ro.boot.dsa.gapps"))}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, ours = root / "target-files.zip", root / "ours.apk"
            ours.write_bytes(overlay({"integer": {"timeout": {ANY: (INTEGER, 0)}}}, priority=100))
            with zipfile.ZipFile(source, "w") as z:
                z.writestr(make_image.FRAMEWORK_RES, framework())
                z.writestr("META/apkcerts.txt", 'name="cuttlefish.apk" certificate="c" private_key="k"\n'
                                                'name="play.apk" certificate="c" private_key="k"\n')
                z.writestr("META/vendor_filesystem_config.txt", "vendor/bin/sh 0 2000 755 capabilities=0x0\n")
                z.writestr("META/filesystem_config.txt", "system/bin/sh 0 2000 755 capabilities=0x0\n")
                z.writestr("VENDOR/etc/selinux/vendor_file_contexts",
                           "/vendor/bin/sh u:object_r:vendor_shell_exec:s0\n")
                for name, data in ones.items():
                    z.writestr(name, data)
            folded, names = make_image.fold_framework_overlays(source, ours)
            self.assertEqual(names, {"VENDOR/overlay/cuttlefish.apk", make_image.FRAMEWORK_OVERLAY_APK})
            make_image.modify(source, root / "modified.zip", folded_framework=(folded, names))
            with zipfile.ZipFile(root / "modified.zip") as z:
                found = z.namelist()
                self.assertEqual(z.read(make_image.FRAMEWORK_RES), folded)
                self.assertNotIn("VENDOR/overlay/cuttlefish.apk", found)
                self.assertIn("VENDOR/overlay/play.apk", found)
                certificates = z.read("META/apkcerts.txt").decode()
                self.assertNotIn("cuttlefish", certificates)
                self.assertIn('name="play.apk"', certificates)
                self.assertEqual(make_image.framework_fold_problems(found, z.read), [])
                self.assertEqual(make_image.framework_overlay_in(found, z.read)[0], make_image.FRAMEWORK_RES)
        self.assertEqual(fold_overlays.values(folded)["integer", "timeout"], {ANY: (INTEGER, 0)})

    def test_nfr4_an_overlay_that_was_left_beside_framework_res_is_found(self):
        files = {"VENDOR/overlay/left.apk": overlay({"integer": {"timeout": {ANY: (INTEGER, 5)}}})}
        self.assertEqual(len(make_image.framework_fold_problems(list(files), files.get)), 1)


if __name__ == "__main__":
    unittest.main()
