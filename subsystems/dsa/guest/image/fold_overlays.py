"""Puts the static overlays of the framework into framework-res itself.

As Android starts, the zygote runs idmap2 and waits for it when an image has a static overlay of
the package "android", whatever that overlay changes, and every process maps each such overlay and
what idmap2 wrote of it. What an overlay says is known as the image is made, so it is written into
framework-res here, and nothing is left for idmap2.

Every resource keeps the value that Android gave it with the overlays:

- An overlay replaces a resource of the same type and name. Android looks for the best value of
  the target's and of the overlay's for a device, and takes the overlay's unless the target's is for
  a configuration that fits better. One set of values has the same answer when it has the values of
  both, and the overlay's where both have one for the same configuration.
- A style, an array or a plural is one value: the overlay's replaces the whole of it.
- Overlays apply one after the other, in the order Android sorts them (static_order()).
- What only an overlay has is added with a name of its own, which no later overlay can meet.
- A reference to one of the overlay's own resources leads to the framework's of that name, if there
  is one, as it did.

folded_problems() reads the result again and compares it, by names, with what the overlays say.
"""
import hashlib
import io
import json
import struct
import zipfile

from android_resources import (ARSC_ENTRY_COMPACT, ARSC_ENTRY_COMPLEX, ARSC_NO_ENTRY, ARSC_PACKAGE,
                               ARSC_TABLE, ARSC_TYPE, ARSC_TYPE_SPARSE, ARSC_TYPE_SPEC, XML_FILE, XML_RESOURCE_MAP,
                               XML_START_ELEMENT, XML_STRING_POOL, XML_TYPE_STRING, XML_UTF8,
                               arsc_entry_offsets, xml_strings)

RECORD = "assets/dsa-folded-overlays.json"
TABLE = "resources.arsc"
MANIFEST = "AndroidManifest.xml"
FRAMEWORK = "android"
FRAMEWORK_ID = 0x01
OVERLAY_ID = 0x7F
# The partitions Android reads overlays from, the least one first (PackagePartitions).
PARTITIONS = ("SYSTEM", "VENDOR", "ODM", "OEM", "PRODUCT", "SYSTEM_EXT")

POOL_SORTED = 0x001
ENTRY_PUBLIC = 0x0002
XML_CDATA = 0x0104
# A value that is the number of a resource: a reference, an attribute, and both of a shared library.
REFERENCES = (0x01, 0x02, 0x07, 0x08)
CONFIG_SIZE = 64


class Pool:
    """A string pool that strings can be added to. What is there keeps its place."""

    def __init__(self, table, at):
        (_, self.header_size, self.size, self.count, self.style_count, self.flags, strings,
         styles) = struct.unpack_from("<HHIIIIII", table, at)
        chunk = table[at:at + self.size]
        self.chunk = bytes(chunk)
        offsets = struct.unpack_from(f"<{self.count + self.style_count}I", chunk, self.header_size)
        self.offsets = list(offsets[:self.count])
        self.style_offsets = list(offsets[self.count:])
        end = styles if self.style_count else self.size
        self.data = bytearray(chunk[strings:end])
        self.styles = chunk[styles:] if self.style_count else b""
        self.texts = xml_strings(table, at)
        self.added = {}

    def add(self, text):
        """The place of `text`, which is added when it was not before."""
        if text not in self.added:
            self.added[text] = len(self.offsets)
            self.data += b"\0" * (-len(self.data) % 4)
            self.offsets.append(len(self.data))
            units = len(text.encode("utf-16-le")) // 2
            if self.flags & XML_UTF8:
                encoded = text.encode("utf-8")
                self.data += _length8(units) + _length8(len(encoded)) + encoded + b"\0"
            else:
                if units > 0x7FFF:
                    raise ValueError("a string is too long for the resource table")
                self.data += struct.pack("<H", units) + text.encode("utf-16-le") + b"\0\0"
        return self.added[text]

    def spans(self, index):
        """The marks of a styled string: each one's name and the characters it is over."""
        if index >= self.style_count:
            return ()
        at, spans = self.style_offsets[index], []
        while True:
            (name,) = struct.unpack_from("<I", self.styles, at)
            if name == 0xFFFFFFFF:
                return tuple(spans)
            spans.append((self.texts[name], *struct.unpack_from("<II", self.styles, at + 4)))
            at += 12

    def bytes(self):
        if not self.added:
            return self.chunk
        self.data += b"\0" * (-len(self.data) % 4)
        offsets = struct.pack(f"<{len(self.offsets) + self.style_count}I", *self.offsets, *self.style_offsets)
        strings = self.header_size + len(offsets)
        styles = strings + len(self.data) if self.style_count else 0
        size = strings + len(self.data) + len(self.styles)
        # What is added is at the end, so the strings are in no order any more.
        header = struct.pack("<HHIIIIII", XML_STRING_POOL, self.header_size, size, len(self.offsets),
                             self.style_count, self.flags & ~POOL_SORTED, strings, styles)
        return header + self.chunk[len(header):self.header_size] + offsets + bytes(self.data) + self.styles


def _length8(length):
    if length > 0x7FFF:
        raise ValueError("a string is too long for the resource table")
    return bytes([length]) if length < 0x80 else bytes([0x80 | length >> 8, length & 0xFF])


class Entry:
    """A resource's value in one configuration. `value` is a type and a number, or None for a bag:
    then `parent` is the number of the one it goes on from and `items` has (name, type, number). `compact` says
    that it was written in half the room."""

    def __init__(self, flags, value=None, parent=0, items=(), compact=False):
        self.compact = compact
        self.flags, self.value, self.parent, self.items = flags, value, parent, tuple(items)

    @classmethod
    def read(cls, table, at):
        """The entry at `at`, and the place of its name among the names."""
        size, flags = struct.unpack_from("<HH", table, at)
        if flags & ARSC_ENTRY_COMPACT:
            (number,) = struct.unpack_from("<I", table, at + 4)
            return cls(flags & 0xFF & ~ARSC_ENTRY_COMPACT, (flags >> 8, number), compact=True), size
        (key,) = struct.unpack_from("<I", table, at + 4)
        if not flags & ARSC_ENTRY_COMPLEX:
            return cls(flags, struct.unpack_from("<BI", table, at + size + 3)), key
        parent, count = struct.unpack_from("<II", table, at + 8)
        items, at = [], at + size
        for _ in range(count):
            (name,) = struct.unpack_from("<I", table, at)
            item_size, _, kind, number = struct.unpack_from("<HBBI", table, at + 4)
            items.append((name, kind, number))
            at += 4 + item_size
        return cls(flags, None, parent, items), key

    def bytes(self, key):
        if self.value is not None and self.compact and key <= 0xFFFF:
            return struct.pack("<HHI", key, self.value[0] << 8 | self.flags | ARSC_ENTRY_COMPACT, self.value[1])
        if self.value is not None:
            return struct.pack("<HHIHBBI", 8, self.flags & ~ARSC_ENTRY_COMPLEX, key, 8, 0, *self.value)
        return (struct.pack("<HHIII", 16, self.flags | ARSC_ENTRY_COMPLEX, key, self.parent, len(self.items))
                + b"".join(struct.pack("<IHBBI", name, 8, 0, kind, number) for name, kind, number in self.items))


def config_key(config):
    """A configuration without its size, which grew over the releases with zeros for what is new."""
    return bytes(config[4:]).rstrip(b"\0")


class Package:
    """One package of a compiled resource table: its names and its values."""

    def __init__(self, table, at):
        kind, header_size, size = struct.unpack_from("<HHI", table, at)
        if kind != ARSC_PACKAGE:
            raise ValueError("the resource table has something beside its strings and its packages")
        (self.id,) = struct.unpack_from("<I", table, at + 8)
        type_strings, _, key_strings = struct.unpack_from("<III", table, at + 8 + 4 + 256)
        if type_strings != header_size:
            raise ValueError("the names of the types are not the package's first")
        self.types = Pool(table, at + type_strings)
        if key_strings != type_strings + self.types.size:
            raise ValueError("the names of the resources do not follow those of the types")
        self.keys = Pool(table, at + key_strings)
        self.header = bytes(table[at:at + header_size])
        # What follows, in its order: [kind, type, the chunk, what was read of it, whether it has a place
        # for each value alone, and not for each resource of the type].
        self.chunks = []
        self.counts = {}
        child = at + key_strings + self.keys.size
        while child < at + size:
            kind, _, child_size = struct.unpack_from("<HHI", table, child)
            chunk = bytes(table[child:child + child_size])
            type_id = chunk[8] if kind in (ARSC_TYPE, ARSC_TYPE_SPEC) else None
            if kind == ARSC_TYPE_SPEC:
                (self.counts[type_id],) = struct.unpack_from("<I", chunk, 12)
            sparse = kind == ARSC_TYPE and bool(chunk[9] & ARSC_TYPE_SPARSE)
            self.chunks.append([kind, type_id, chunk, None, sparse])
            child += child_size

    def each_type(self):
        """(place, type, configuration, {index: (entry, name's place)}) of each chunk of values."""
        for place, chunk in enumerate(self.chunks):
            if chunk[0] != ARSC_TYPE:
                continue
            if chunk[3] is None:
                chunk[3] = self._entries(chunk[2])
            yield (place, chunk[1], *chunk[3])

    @staticmethod
    def _entries(chunk):
        _, header_size, _ = struct.unpack_from("<HHI", chunk, 0)
        _, flags, _, count, start = struct.unpack_from("<BBHII", chunk, 8)
        (config_size,) = struct.unpack_from("<I", chunk, 20)
        return (chunk[20:20 + config_size],
                {index: Entry.read(chunk, start + offset)
                 for index, offset in arsc_entry_offsets(chunk, header_size, flags, count)})

    def set(self, type_id, index, config, entry, name_at):
        key, last = config_key(config), None
        for place, of, found, entries in self.each_type():
            if of != type_id:
                continue
            last = place
            if config_key(found) == key:
                entries[index] = (entry, name_at)
                self.chunks[place][2] = None
                return
        if last is None:
            raise ValueError(f"no value of the type {self.types.texts[type_id - 1]} is there")
        if len(config) > CONFIG_SIZE:
            raise ValueError("a configuration says more than this knows of")
        config = struct.pack("<I", CONFIG_SIZE) + config[4:] + b"\0" * (CONFIG_SIZE - len(config))
        self.chunks.insert(last + 1, [
            ARSC_TYPE, type_id, None, (config, {index: (entry, name_at)}), True])

    def bytes(self, varies):
        made = {}
        for _, type_id, *_ in self.each_type():
            made[type_id] = made.get(type_id, 0) + 1
        body = []
        for kind, type_id, chunk, read, sparse in self.chunks:
            if kind == ARSC_TYPE_SPEC:
                chunk = self._spec(chunk, type_id, varies, made.get(type_id, 0))
            elif chunk is None:
                chunk = self._values(type_id, *read, sparse)
            body.append(chunk)
        body = b"".join(body)
        types, keys = self.types.bytes(), self.keys.bytes()
        header = bytearray(self.header)
        struct.pack_into("<I", header, 4, len(header) + len(types) + len(keys) + len(body))
        struct.pack_into("<I", header, 8 + 4 + 256 + 8, len(header) + len(types))
        return bytes(header) + types + keys + body

    def _spec(self, chunk, type_id, varies, made):
        _, header_size, _ = struct.unpack_from("<HHI", chunk, 0)
        own, res0, types_count, count = struct.unpack_from("<BBHI", chunk, 8)
        flags = list(struct.unpack_from(f"<{count}I", chunk, header_size))
        flags += [0] * (self.counts[type_id] - count)
        for (of, index), differs in varies.items():
            if of == type_id:
                flags[index] |= differs
        return (struct.pack("<HHIBBHI", ARSC_TYPE_SPEC, header_size, header_size + 4 * len(flags), own, res0,
                            made if types_count else 0, len(flags))
                + chunk[16:header_size] + struct.pack(f"<{len(flags)}I", *flags))

    def _values(self, type_id, config, entries, sparse):
        places, data = {}, bytearray()
        for index in sorted(entries):
            entry, name_at = entries[index]
            places[index] = len(data)
            data += entry.bytes(name_at)
        # A place is a count of four bytes in 16 bits then.
        sparse = sparse and len(data) < 4 * 0xFFFF
        if sparse:
            count, flags = len(places), ARSC_TYPE_SPARSE
            offsets = b"".join(struct.pack("<HH", index, place // 4) for index, place in places.items())
        else:
            count, flags = self.counts[type_id], 0
            offsets = struct.pack(f"<{count}I", *(places.get(index, ARSC_NO_ENTRY) for index in range(count)))
        header_size = 20 + len(config)
        start = header_size + len(offsets)
        return (struct.pack("<HHIBBHII", ARSC_TYPE, header_size, start + len(data), type_id, flags, 0, count, start)
                + bytes(config) + offsets + bytes(data))


class Table:
    """A compiled resource table. framework-res has a package for each set of resources that was made
    before its numbers were final, all of one id, each with types of its own."""

    def __init__(self, table):
        kind, header_size, size, count = struct.unpack_from("<HHII", table, 0)
        if kind != ARSC_TABLE:
            raise ValueError("not a compiled resource table")
        self.header = bytes(table[:header_size])
        self.strings = Pool(table, header_size)
        self.packages, at = [], header_size + self.strings.size
        while at < size:
            self.packages.append(Package(table, at))
            at += struct.unpack_from("<I", table, at + 4)[0]
        self.id = self.packages[0].id
        if len(self.packages) != count or any(package.id != self.id for package in self.packages):
            raise ValueError("the resource table has packages of more than one id")
        self.names, self.ids, self.package_of = {}, {}, {}
        self.name_at, self.public = {}, {}
        for package in self.packages:
            for type_id in package.counts:
                if type_id in self.package_of:
                    raise ValueError(f"two packages have the type {type_id:#x}")
                self.package_of[type_id] = package
            for _, type_id, _, entries in package.each_type():
                for index, (entry, name_at) in entries.items():
                    number = self.id << 24 | type_id << 16 | index
                    name = (package.types.texts[type_id - 1], package.keys.texts[name_at])
                    # One whose number was made final later is there under both. A name leads to the
                    # first, for an overlay as well, and the other is told by its number here.
                    if self.ids.setdefault(name, number) != number:
                        name = (name[0], f"{name[1]}@{number:#x}")
                        self.ids[name] = number
                    self.names[number] = name
                    self.name_at[number], self.public[number] = name_at, entry.flags & ENTRY_PUBLIC

    def each_value(self):
        """(number, configuration, entry) of each value."""
        for package in self.packages:
            for _, type_id, config, entries in package.each_type():
                for index, (entry, _) in entries.items():
                    yield self.id << 24 | type_id << 16 | index, config, entry

    def set(self, number, config, entry):
        """Gives the resource `number` the value `entry` in the configuration `config`."""
        type_id = number >> 16 & 0xFF
        self.package_of[type_id].set(type_id, number & 0xFFFF, config, entry, self.name_at[number])

    def add(self, name):
        """A number for a new resource, "type" and "name", after all others of its type."""
        kind, key = name
        package = self.packages[0]
        if name in self.ids:
            raise ValueError(f"{kind}/{key} is there already")
        if kind not in package.types.texts:
            raise ValueError(f"the framework has no resources of the type {kind}")
        type_id = package.types.texts.index(kind) + 1
        index = package.counts[type_id]
        if index >= 0xFFFF:
            raise ValueError(f"the type {kind} has no room for another resource")
        package.counts[type_id] += 1
        number = self.id << 24 | type_id << 16 | index
        self.names[number], self.ids[name] = name, number
        self.name_at[number], self.public[number] = package.keys.add(key), 0
        return number

    def bytes(self, changed):
        """The table again. `changed` are the resources whose configurations may be others now."""
        configs = {number: [] for number in changed}
        if changed:
            for number, config, _ in self.each_value():
                if number in configs:
                    configs[number].append(config)
        varies = {package: {} for package in self.packages}
        for number, found in configs.items():
            type_id = number >> 16 & 0xFF
            varies[self.package_of[type_id]][type_id, number & 0xFFFF] = configs_differ(found)
        body = self.strings.bytes() + b"".join(package.bytes(varies[package]) for package in self.packages)
        header = bytearray(self.header)
        struct.pack_into("<I", header, 4, len(header) + len(body))
        return bytes(header) + body


# What two configurations can differ in: where it is, in bytes, and the mark of it in a table.
CONFIG_PARTS = [
    (4, 6, 0x0001), (6, 8, 0x0002), (8, 12, 0x0004), (36, 48, 0x0004), (52, 64, 0x0004), (13, 14, 0x0008),
    (16, 17, 0x0010), (18, 19, 0x0020), (17, 18, 0x0040), (12, 13, 0x0080), (14, 16, 0x0100),
    (20, 24, 0x0200), (32, 36, 0x0200), (24, 28, 0x0400), (29, 30, 0x1000), (30, 32, 0x2000),
    (48, 49, 0x8000), (49, 50, 0x10000), (19, 20, 0x20000),
]
SCREEN_LAYOUT = 28
SCREEN_LAYOUT_DIRECTION = 0xC0


def configs_differ(configs):
    """The marks of all that `configs` differ in, which say what a change of the device's
    configuration may change."""
    full = [bytes(config) + b"\0" * (CONFIG_SIZE - len(config)) for config in configs]
    marks = 0
    for first, last, mark in CONFIG_PARTS:
        if len({config[first:last] for config in full}) > 1:
            marks |= mark
    if len({config[SCREEN_LAYOUT] & ~SCREEN_LAYOUT_DIRECTION for config in full}) > 1:
        marks |= 0x0800
    if len({config[SCREEN_LAYOUT] & SCREEN_LAYOUT_DIRECTION for config in full}) > 1:
        marks |= 0x4000
    return marks


# -------- compiled XML files --------

def xml_values(axml):
    """Where the numbers of resources can be in a compiled XML file: (place of the number, its type) of
    each attribute's and each text's value, and of each name's number with None."""
    found = []
    kind, at, _ = struct.unpack_from("<HHI", axml, 0)
    if kind != XML_FILE:
        raise ValueError("not a compiled XML file")
    while at < len(axml):
        kind, header_size, size = struct.unpack_from("<HHI", axml, at)
        if kind == XML_RESOURCE_MAP:
            found += [(place, None) for place in range(at + header_size, at + size, 4)]
        elif kind == XML_START_ELEMENT:
            body = at + header_size
            start, each, count = struct.unpack_from("<HHH", axml, body + 8)
            for index in range(count):
                value = body + start + index * each + 12
                found.append((value + 4, axml[value + 3]))
        elif kind == XML_CDATA:
            value = at + header_size + 4
            found.append((value + 4, axml[value + 3]))
        at += size
    return found


def xml_with(axml, number_of):
    """The compiled XML file with each number of a resource as `number_of` gives it."""
    result = bytearray(axml)
    for place, kind in xml_values(axml):
        if kind is None or kind in REFERENCES:
            struct.pack_into("<I", result, place, number_of(struct.unpack_from("<I", axml, place)[0]))
    return bytes(result)


def manifest_overlay(axml):
    """What an APK's manifest says of the overlay it is, with its "package", or None for no overlay."""
    kind, at, _ = struct.unpack_from("<HHI", axml, 0)
    if kind != XML_FILE:
        raise ValueError("not a compiled XML file")
    strings, package = [], None
    while at < len(axml):
        kind, header_size, size = struct.unpack_from("<HHI", axml, at)
        if kind == XML_STRING_POOL:
            strings = xml_strings(axml, at)
        elif kind == XML_START_ELEMENT:
            body = at + header_size
            _, name, start, each, count = struct.unpack_from("<IIHHH", axml, body)
            found = {}
            for index in range(count):
                _, attribute, _, _, _, value_kind, value = struct.unpack_from(
                    "<IIIHBBI", axml, body + start + index * each)
                found[strings[attribute]] = strings[value] if value_kind == XML_TYPE_STRING else value
            if strings[name] == "manifest":
                package = found.get("package")
            elif strings[name] == "overlay":
                return {**found, "package": package}
        at += size
    return None


# -------- which overlays, and in which order --------

def static_overlay(apk, target=FRAMEWORK):
    """What the manifest of the APK `apk` says when it is an overlay of `target` that is always on:
    a static one that asks for no property. None for any other."""
    try:
        with zipfile.ZipFile(io.BytesIO(apk)) as z:
            overlay = manifest_overlay(z.read(MANIFEST))
    except (zipfile.BadZipFile, KeyError, ValueError, struct.error, IndexError):
        return None
    if (overlay is None or overlay.get("targetPackage") != target or not overlay.get("isStatic")
            or overlay.get("requiredSystemPropertyName") or overlay.get("requiredSystemPropertyValue")):
        return None
    return overlay


def static_overlays(names, read):
    """[(path, APK)] of the overlays of the framework in the target_files with `names` that are always
    on, in the order Android applies them: by partition, then by priority, then by where they are."""
    found = []
    for name in names:
        partition, _, rest = name.partition("/")
        if partition in PARTITIONS and rest.startswith("overlay/") and rest.endswith(".apk"):
            apk = read(name)
            overlay = static_overlay(apk)
            if overlay is not None:
                found.append((PARTITIONS.index(partition), overlay.get("priority", 0), name, apk))
    configured = sorted(name for name in names if name.partition("/")[0] in PARTITIONS
                        and name.partition("/")[2] in ("overlay/config/config.xml",
                                                       "overlay/partition_order.xml", "etc/partition_order.xml"))
    if found and configured:
        raise ValueError(f"{', '.join(configured)} says which overlays are on and in what order, "
                         "which is not read here")
    return [(name, apk) for _, _, name, apk in sorted(found, key=lambda one: one[:3])]


# -------- folding --------

def fold(framework, overlays):
    """framework-res.apk with every value of `overlays` ([(path, APK)], each over the ones before) in it."""
    with zipfile.ZipFile(io.BytesIO(framework)) as z:
        infos = z.infolist()
        files = {info.filename: z.read(info) for info in infos}
    if RECORD in files:
        raise ValueError("overlays were put into this framework-res before")
    published = hashlib.sha256(files[TABLE]).hexdigest()
    table = Table(files[TABLE])
    if table.id != FRAMEWORK_ID:
        raise ValueError("this is not the framework's resource table")
    added, changed = {}, set()
    for place, (path, apk) in enumerate(overlays):
        _fold_one(table, files, added, changed, place, path, apk)
    result = table.bytes(changed)
    record = {"published_resources": published, "resources": hashlib.sha256(result).hexdigest(),
              "overlays": [{"file": path, "sha256": hashlib.sha256(apk).hexdigest()} for path, apk in overlays]}
    added[RECORD] = (json.dumps(record, indent=2, sort_keys=True) + "\n").encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for info in infos:
            z.writestr(info, result if info.filename == TABLE else files[info.filename],
                       compress_type=info.compress_type)
        for name, data in added.items():
            z.writestr(zipfile.ZipInfo(name, (2008, 1, 1, 0, 0, 0)), data, compress_type=zipfile.ZIP_DEFLATED)
    return out.getvalue()


def own_name(place, name):
    """The name in the framework of what only the overlay at `place` has."""
    return name[0], f"dsa_overlay{place}_{name[1]}"


def _fold_one(table, files, added, changed, place, path, apk):
    with zipfile.ZipFile(io.BytesIO(apk)) as z:
        overlay = manifest_overlay(z.read(MANIFEST))
        if overlay is None or "resourcesMap" in overlay:
            raise ValueError(f"{path} says by a map of its own what it replaces, which is not read here")
        theirs = {name: z.read(name) for name in z.namelist()}
    source = Table(theirs[TABLE])
    if source.id != OVERLAY_ID:
        raise ValueError(f"{path} has resources of another package than its own")
    numbers = {number: table.ids[name] for number, name in source.names.items() if name in table.ids}
    for number, name in sorted(source.names.items()):
        if number not in numbers:
            numbers[number] = table.add(own_name(place, name))

    def number_of(number):
        if number >> 24 != OVERLAY_ID:
            return number
        if number not in numbers:
            raise ValueError(f"{path} names the resource {number:#x}, which it does not have")
        return numbers[number]

    def value_of(kind, number):
        if kind in REFERENCES:
            return kind, number_of(number)
        if kind != XML_TYPE_STRING:
            return kind, number
        text = source.strings.texts[number]
        if source.strings.spans(number):
            raise ValueError(f"{path} has a string with marks in it, which is not written here")
        if text in theirs:
            data = theirs[text]
            to = f"res/dsa_overlay{place}/{text.removeprefix('res/')}"
            if to in files:
                raise ValueError(f"the framework has a file {to} already")
            is_xml = data[:4] == struct.pack("<HH", XML_FILE, 8)
            added[to] = xml_with(data, number_of) if is_xml else data
            text = to
        return kind, table.strings.add(text)

    for theirs_number, config, entry in source.each_value():
        number = numbers[theirs_number]
        flags = entry.flags & ~ENTRY_PUBLIC | table.public[number]
        if entry.value is not None:
            made = Entry(flags, value_of(*entry.value), compact=entry.compact)
        else:
            # Android looks for an item of a bag by its number, among numbers that go up.
            items = [(number_of(name), *value_of(kind, value)) for name, kind, value in entry.items]
            made = Entry(flags, None, number_of(entry.parent), sorted(items, key=lambda item: item[0]))
        table.set(number, config, made)
        changed.add(number)


# -------- what it says, by names --------

def values(apk, rename=None, framework=None):
    """{(type, name): {configuration: value}} of all that an APK's resources say, with no number and no place in
    it: a resource is its name, a string its text, a file what is in it. `rename` gives a resource's name, and
    `framework` has the names of the framework's, by number, for an overlay of it."""
    with zipfile.ZipFile(io.BytesIO(apk)) as z:
        files = {name: z.read(name) for name in z.namelist() if name.startswith("res/")}
        table = Table(z.read(TABLE))
    named = {**(framework or {}),
             **{number: rename(name) if rename else name for number, name in table.names.items()}}

    def resource(number):
        return named.get(number, number)

    def file(data):
        if data[:4] != struct.pack("<HH", XML_FILE, 8):
            return "file", hashlib.sha256(data).hexdigest()
        places = [(place, kind) for place, kind in xml_values(data) if kind is None or kind in REFERENCES]
        told = [resource(struct.unpack_from("<I", data, place)[0]) for place, _ in places]
        rest = bytearray(data)
        for place, _ in places:
            struct.pack_into("<I", rest, place, 0)
        return "file", hashlib.sha256(rest).hexdigest(), tuple(told)

    def value(kind, number):
        if kind in REFERENCES:
            return kind, resource(number)
        if kind != XML_TYPE_STRING:
            return kind, number
        text = table.strings.texts[number]
        return file(files[text]) if text in files else (kind, text, table.strings.spans(number))

    found = {}
    for number, config, entry in table.each_value():
        if entry.value is not None:
            said = value(*entry.value)
        else:
            said = ("bag", resource(entry.parent),
                    tuple(sorted(((resource(name), value(kind, item)) for name, kind, item in entry.items),
                                 key=repr)))
        found.setdefault(named[number], {})[config_key(config)] = said
    return found


def folded_problems(published, overlays, folded):
    """What the framework-res `folded` says otherwise than `published` does with `overlays` over it."""
    wanted = values(published)
    numbers = _numbers(published)
    framework = {number: name for name, number in numbers.items()}
    for place, (_, apk) in enumerate(overlays):
        there = set(wanted)
        told = values(apk, lambda name: name if name in there else own_name(place, name), framework)
        for name, configs in told.items():
            wanted.setdefault(name, {}).update(configs)
    found = values(folded)
    problems = [f"{kind}/{name} is not what the overlays make of it" for kind, name in sorted(
        name for name in wanted.keys() | found.keys() if wanted.get(name) != found.get(name))]
    now = _numbers(folded)
    problems += [f"{kind}/{name} has another number" for (kind, name), number in sorted(numbers.items())
                 if now.get((kind, name)) != number]
    return problems


def _numbers(apk):
    with zipfile.ZipFile(io.BytesIO(apk)) as z:
        return Table(z.read(TABLE)).ids


def record_of(apk):
    """What fold() wrote of the overlays in this framework-res, or None."""
    try:
        with zipfile.ZipFile(io.BytesIO(apk)) as z:
            return json.loads(z.read(RECORD))
    except (zipfile.BadZipFile, KeyError, ValueError):
        return None
