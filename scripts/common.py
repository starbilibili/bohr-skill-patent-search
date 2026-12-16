"""Shared file boundaries, evidence matching and portable readers."""

import sqlite3, html
from decimal import Decimal, getcontext
import argparse, base64, csv, datetime, hashlib, io, json, math, os, re, shlex
import shutil, stat, subprocess, sys, tempfile, unicodedata, zipfile, zlib
import xml.etree.ElementTree as ET
from collections import defaultdict, Counter
from pathlib import Path
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[1]


def as_dict(v):
    return v if isinstance(v, dict) else {}


def as_list(v):
    return v if isinstance(v, list) else []


def as_str(v):
    return v if isinstance(v, str) else ""


def dump(v):
    return json.dumps(
        v, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def digest(v):
    return hashlib.sha256(v if isinstance(v, bytes) else dump(v).encode()).hexdigest()


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


# Each CLI process handles one batch. Keep the resolved roots for subsequent
# reads and writes, including paths reconstructed from the inventory.
_batch_roots = set()


def absolute(p):
    raw = Path(p).absolute()
    require(not raw.is_symlink(), "symlink boundary " + str(raw))
    require(".." not in raw.parts, "unsafe parent")
    if _batch_roots:
        for parent in raw.parents:
            if parent in _batch_roots:
                require(not parent.is_symlink(), "symlink boundary " + str(parent))
                break
            if parent.is_symlink():
                # Resolve only the prefix preceding this link. An ancestor
                # outside the batch (e.g. the system temp alias) is allowed.
                base = parent.parent.resolve()
                require(
                    not any(base.is_relative_to(root) for root in _batch_roots),
                    "symlink boundary " + str(parent),
                )
    return raw.resolve()


def safe(rel):
    require(
        isinstance(rel, str)
        and rel
        and not re.search(r"(^/|\\|^[A-Za-z]:|[\x00])", rel)
        and all(t not in (".", "..", "") for t in rel.split("/")),
        "unsafe path " + str(rel),
    )
    return rel


def readable(p):
    p = absolute(p)
    m = p.stat().st_mode
    require(stat.S_ISREG(m) and m & 0o444, "file_unreadable " + str(p))
    return p


def sha(p):
    h = hashlib.sha256()
    with readable(p).open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def load(p):
    return json.loads(readable(p).read_text("utf-8-sig"))


def lines(p):
    return [json.loads(l) for l in readable(p).read_text().splitlines() if l]


def chmod(p, m):
    try:
        os.chmod(p, m)
    except OSError:
        pass


def mkdir(p):
    p = absolute(p)
    if not p.exists():
        mkdir(p.parent)
        p.mkdir(exist_ok=True)
        chmod(p, 0o755)
    return p


@contextmanager
def atomic(p):
    p = absolute(p)
    require(not p.is_relative_to("/input"), "read-only input")
    mkdir(p.parent)
    fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".tmp")
    os.close(fd)
    try:
        yield Path(tmp)
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    finally:
        Path(tmp).unlink(missing_ok=True)


def write(p, v):
    with atomic(p) as t:
        if isinstance(v, bytes):
            t.write_bytes(v)
        else:
            t.write_text(v if isinstance(v, str) else dump(v) + "\n", "utf8")


def write_lines(p, rows):
    write(p, "".join(dump(x) + "\n" for x in rows))


def replay_command(w, roots=None):
    argv, inv = sys.argv, roots or load(w / "patent_inventory.json")
    roots = [
        (ROOT, "S"),
        (Path(inv["input"]), "I"),
        (w, "W"),
        (Path(inv["output"]), "O"),
    ]
    roots.sort(key=lambda pair: len(str(pair[0])), reverse=True)

    def portable(arg):
        option, sep, value = (
            arg.partition("=") if arg.startswith("--") else ("", "", arg)
        )
        if (
            value
            and not value.startswith(("-", "{"))
            and ("/" in value or (len(value) < 230 and Path(value).exists()))
        ):
            path = Path(value).resolve()
            prefix = shlex.quote(option + sep) if sep else ""
            for base, variable in roots:
                if path.is_relative_to(base):
                    tail = path.relative_to(base).as_posix()
                    suffix = "" if tail == "." else "/" + shlex.quote(tail)
                    return prefix + '"$' + variable + '"' + suffix
            if Path(value).is_absolute():
                return prefix + '"$W"/' + shlex.quote(path.name)
        return shlex.quote(arg)

    return (
        'python3 -B "$S"/scripts/'
        + shlex.quote(Path(argv[0]).name)
        + " "
        + " ".join(portable(arg) for arg in argv[1:])
    )


def trace(w, tool, inputs, outputs, **extra):
    p = w / "tool_trace.jsonl"
    inv = load(w / "patent_inventory.json")
    history = lines(p) if p.exists() else []
    row = dict(
        tool=tool,
        timestamp=now(),
        input_sha256=digest(inputs),
        output_sha256=digest(outputs),
        replay_cmd=replay_command(w, inv),
        **extra,
    )
    write_lines(p, history + [row])


class BatchParser(argparse.ArgumentParser):
    def parse_args(self, *args, **kwargs):
        opts = super().parse_args(*args, **kwargs)
        _batch_roots.clear()
        for name in ("work", "input", "output"):
            path = getattr(opts, name, None)
            if path:
                _batch_roots.add(absolute(path))
        # Resolve the roots together, independent of argument order. During
        # replay keep auxiliary paths intact until inventory() registers the
        # input and output roots and readable() can check every component.
        for name, value in vars(opts).items():
            if isinstance(value, Path):
                if hasattr(opts, "input") or name in (
                    "work",
                    "output",
                    "facets_out",
                ):
                    setattr(opts, name, absolute(value))
                else:
                    absolute(value)
                    setattr(opts, name, value.absolute())
        return opts


def parser(*names):
    a = BatchParser()
    a.add_argument("--work", type=Path, required=True)
    a.add_argument("--stdlib-only", action="store_true")
    for n in names:
        a.add_argument("--" + n, type=Path)
    return a


def run(main):
    try:
        main()
    except Exception as e:
        if "--work" in sys.argv:
            w = absolute(sys.argv[sys.argv.index("--work") + 1])
            if (w / "patent_inventory.json").is_file():
                write(
                    w / "blocking_issues.json",
                    dict(blocking_issues=[str(e)[:400]], stage=Path(sys.argv[0]).stem),
                )
        print("BLOCKED", str(e)[:390], file=sys.stderr)
        sys.exit(2)


def separate(*paths):
    for a in paths:
        for b in paths:
            if a is not b:
                require(not a.is_relative_to(b), "overlapping roots")
    require(len(set(paths)) == len(paths), "duplicate root")


BODY_HEADING = re.compile(
    r"^(?:(?:\d+(?:\.\d+)*\.?|[IVXLCDM]+\.)\s+)?(?:materials and methods|appendix|appendices|supplement(?:ary)?|acknowledg(?:e)?ments?|data availability|methods|results|discussion|conclusions?|附录|补充材料|致谢|方法|结果)(?:\b|[一二三四A-Z])",
    re.I,
)


def leaves_references(title, line):
    return bool(
        BODY_HEADING.match(title)
        and len(line) <= 80
        and not re.match(
            r"^(methods?|results?|discussion)\s+(?:in|of|for|on)\b", title, re.I
        )
        and not (
            re.match(r"^(?:methods?|results?|discussion)\s+\w", title, re.I)
            and not re.match(r"^(?:#|\\section|\d)", line)
        )
        and not re.search(
            r"[。.:：]$|et al\.|press|publisher|pp?\. *\d|出版社|\d+[-–]\d+|https?://|doi\b|10\.\d{4,}/|(?:19|20)\d{2}",
            line,
            re.I,
        )
    )


def normalize(s, join=False):
    s = (
        unicodedata.normalize("NFKC", s)
        .translate(str.maketrans("–—−‐‑“”’‘", '-----""' + "''"))
        .replace("\xad", "")
    )
    s = re.sub(r"(?<=\w)-[ \t]*\r?\n\s*(?=\w)", "\ue000", s)
    return " ".join(s.replace("\ue000", "" if join else "-").split()).casefold()


def quote_in_text(quote, text):
    if not as_str(quote) or not isinstance(text, str):
        return False
    if "\f" in text:
        if text.count("\f") != 1 or re.search(
            r"(?:^|[\n\f])\s*#*\s*(references|bibliography|参考文献)\s*(?:\n|$)",
            text,
            re.I,
        ):
            return False
        left, right = text.split("\f", 1)
        if quote_in_text(quote, left) or quote_in_text(quote, right):
            return False
        text = left.rstrip() + "\n" + right.lstrip()
    for join in (True, False):
        bits = [
            b.strip()
            for b in re.split(r"\.{3,}|…", normalize(quote, join))
            if b.strip()
        ]
        pos = 0
        body = normalize(text, join)
        for b in bits:
            pattern = (
                (r"(?<!\d)(?<!\d\.)" if b[0].isdigit() else "")
                + re.escape(b)
                + (r"(?!\d|\.\d)" if b[-1].isdigit() else "")
            )
            found = re.compile(pattern).search(body, pos)
            if not found:
                break
            pos = found.end()
        else:
            if bits:
                return True
    return False


def compact(anchors, max_n=12):
    if isinstance(anchors, str):
        matches = list(
            re.finditer(r"\[[^\]\n]*:(?:l\d+-l\d+|col\d+(?:-\d+)?)\]", anchors)
        )
        if len(matches) <= max_n:
            return anchors.rstrip(" ,|")
        return (
            anchors[: matches[max_n - 1].end()].rstrip(" ,|")
            + f" …(+{len(matches) - max_n})"
        )
    a = [str(x).strip(" ,|[]–-") for x in anchors]
    return ", ".join(a[:max_n]) + (f" …(+{len(a) - max_n})" if len(a) > max_n else "")


compact_anchors = compact


def decode(b):
    for e in (
        ["utf-8-sig"]
        + (["utf-16"] if b.startswith((b"\xff\xfe", b"\xfe\xff")) else [])
        + ["gb18030", "cp1252"]
    ):
        try:
            return b.decode(e), e
        except UnicodeError:
            pass
    return b.decode("cp1252", "replace"), "cp1252-lossy"


# Empty user password only, PDF Standard Security revisions 2 and 3.
def rc4(key, b):
    s = list(range(256))
    j = 0
    for i in range(256):
        j = (j + s[i] + key[i % len(key)]) % 256
        s[i], s[j] = s[j], s[i]
    i = j = 0
    out = bytearray()
    for x in b:
        i = (i + 1) % 256
        j = (j + s[i]) % 256
        s[i], s[j] = s[j], s[i]
        out.append(x ^ s[(s[i] + s[j]) % 256])
    return bytes(out)


PAD = bytes.fromhex("28bf4e5e4e758a4164004e56fffa01082e2e00b6d0683e802f0ca9fe6453697a")


def md5(b):
    return hashlib.md5(b).digest()


def empty_key(enc, fid):
    rev = enc["/R"]
    if rev == 3 and "/Length" not in enc:
        for bits in (40, 128):
            try:
                return empty_key({**enc, "/Length": bits}, fid)
            except ValueError:
                continue
        raise ValueError("locked")
    require(rev in (2, 3) and enc["/Filter"] == "/Standard", "unsupported encryption")
    n = 5 if rev == 2 else int(enc.get("/Length", 40)) // 8
    key = md5(PAD + enc["/O"] + enc["/P"].to_bytes(4, "little", signed=True) + fid)[:n]
    if rev == 2:
        check = rc4(key, PAD)
    else:
        for _ in range(50):
            key = md5(key)[:n]
        check = md5(PAD + fid)
        for i in range(20):
            check = rc4(bytes(x ^ i for x in key), check)
    require(enc["/U"].startswith(check), "locked")
    return key


def decrypt_stream(key, num, gen, raw, size):
    seed = key + num.to_bytes(3, "little") + gen.to_bytes(2, "little")
    return rc4(md5(seed)[: min(16, len(key) + 5)], raw[:size])


def pdfstr(b):
    if not isinstance(b, bytes):
        return str(b or "")
    if b.startswith((b"\xfe\xff", b"\xff\xfe")):
        return b.decode("utf-16", "replace")
    try:
        return b.decode()
    except UnicodeError:
        return b.decode("cp1252", "replace")


LEX = re.compile(rb"%[^\r\n]*|<<|>>|<[a-fA-F0-9\s]*>|\[|\]|\(|/?[^\s<>\[\]()%/]+")
REF = re.compile(rb"(\d+)\s+\d+\s+R\b")


def pdf_tokens(data):
    i = 0
    while True:
        m = LEX.search(data, i)
        if not m:
            return
        t, i = m[0], m.end()
        if t.startswith(b"%"):
            continue
        if t == b"(":
            depth, buf = 1, bytearray()
            while i < len(data) and depth:
                c = data[i : i + 1]
                i += 1
                if c == b"\\":
                    octal = re.match(rb"[0-7]{1,3}", data[i : i + 3])
                    if octal:
                        buf.append(int(octal[0], 8) % 256)
                        i += len(octal[0])
                        continue
                    c = data[i : i + 1]
                    i += 1
                    if c in (b"\r", b"\n"):
                        i += int(c == b"\r" and data[i : i + 1] == b"\n")
                        continue
                    c = {
                        b"n": b"\n",
                        b"r": b"\r",
                        b"t": b"\t",
                        b"b": b"\b",
                        b"f": b"\f",
                    }.get(c, c)
                else:
                    depth += (c == b"(") - (c == b")")
                if depth:
                    buf.extend(c)
            yield bytes(buf)
        elif t.startswith(b"<") and t != b"<<":
            h = b"".join(t[1:-1].split())
            yield bytes.fromhex((h + b"0" * (len(h) % 2)).decode())
        elif re.fullmatch(rb"[+-]?(?:\d+\.?\d*|\.\d+)", t):
            ref = REF.match(data, m.start())
            if ref:
                yield (int(t),)
                i = ref.end()
            else:
                yield float(t) if b"." in t else int(t)
        else:
            yield t.decode("latin1")


def values(stream):
    for t in stream:
        if t in ("]", ">>"):
            return
        if t in ("[", "<<"):
            a = list(values(stream))
            yield a if t == "[" else dict(zip(a[::2], a[1::2]))
        else:
            yield t


def pdf_lines(stream, maps):
    x = y = ox = oy = leading = 0
    sx = sy = 1
    size, font, stack, spans = 12, "", [], []
    ctm = (1, 0, 0, 1, 0, 0)
    saved = []

    def point(x, y):
        a, b, c, d, e, f = ctm
        return a * x + c * y + e, b * x + d * y + f

    for op in values(pdf_tokens(stream)):
        if not isinstance(op, str) or op.startswith("/"):
            stack.append(op)
            continue
        args, stack = stack, []
        if op == "q":
            saved.append(ctm)
        elif op == "Q" and saved:
            ctm = saved.pop()
        elif op == "cm" and len(args) >= 6:
            a, b, c, d, e, f = args[-6:]
            A, B, C, D, _, _ = ctm
            ctm = (
                a * A + b * C,
                a * B + b * D,
                c * A + d * C,
                c * B + d * D,
                *point(e, f),
            )
        elif op == "BT":
            x = y = ox = oy = 0
            sx = sy = 1
        elif op == "Tf":
            font, size = args[-2:]
        elif op == "Tm":
            sx, sy = args[-6], args[-3]
            x, y = ox, oy = args[-2:]
        elif op in ("Td", "TD"):
            if op == "TD":
                leading = -args[-1]
            x = ox = ox + sx * args[-2]
            y = oy = oy + sy * args[-1]
        elif op == "TL":
            leading = args[-1]
        elif op in ("T*", "'", '"', "Tj", "TJ"):
            if op in ("T*", "'", '"'):
                x = ox
                y = oy = oy - sy * leading
            if op == "T*":
                continue
            cmap = maps.get(font, {})

            def decode(raw):
                if not cmap:
                    return pdfstr(raw)
                n = len(next(iter(cmap)))
                return "".join(
                    cmap.get(raw[i : i + n], "�") for i in range(0, len(raw), n)
                )

            s = "".join(
                decode(v) if isinstance(v, bytes) else (" " if v < -120 else "")
                for v in (args[-1] if op == "TJ" else [args[-1]])
            )
            width = sx * size * sum(1 if ord(c) > 255 else 0.5 for c in s)
            X, Y = point(x, y)
            if s.strip():
                spans.append(
                    (X, Y, s, abs(point(x + width, y)[0] - X), abs(sy * size * ctm[3]))
                )
            x += width
    return spans


def ordered(spans, width):
    rows = sorted(spans, key=lambda s: (-round(s[1], 1), s[0]))
    # Fax OCR often emits one positioned word per Tj. Its nominal font
    # widths can extend past the gutter even when the words do not.
    if (len(rows) > 100 and sum(len(s[2].split()) == 1 for s in rows) > .9 * len(rows)
            and sum(.5 * width <= s[0] <= .52 * width for s in rows) > 12
            and sum(s[0] < .25 * width for s in rows) > 12):
        lines = []
        for right_column in (False, True):
            line = []
            for span in sorted(rows, key=lambda x: -x[1]):
                if (span[0] >= width * .50) != right_column:
                    continue
                if line and line[0][1] - span[1] > 2:
                    lines.append(line)
                    line = []
                line.append(span)
            if line:
                lines.append(line)
        return [
            (line[0][0], line[0][1],
             " ".join(s[2].strip() for s in sorted(line, key=lambda x: x[0])),
             0, line[0][4])
            for line in lines
        ], True
    left = [s for s in rows if s[0] < width * 0.45 and s[0] + s[3] <= width * 0.54]
    right = [s for s in rows if s[0] >= width * 0.48]
    if min(len(left), len(right)) >= 2 and max(
        min(s[1] for s in col) for col in (left, right)
    ) <= min(max(s[1] for s in col) for col in (left, right)):
        top = max(s[1] for s in right)
        return (
            [s for s in rows if s[1] > top]
            + [s for s in left if s[1] <= top]
            + [s for s in right]
            + [s for s in rows if s not in left + right and s[1] <= top]
        ), True
    return rows, False


def cmap_for(data):
    out = {}
    for kind, block in re.findall(rb"beginbf(char|range)(.*?)endbf\1", data, re.S):
        entries = values(pdf_tokens(block))
        for first in entries:
            last = first if kind == b"char" else next(entries)
            dest = next(entries)
            start = int.from_bytes(first, "big")
            count = min(65536, int.from_bytes(last, "big") - start + 1)
            for j in range(count):
                key = (start + j).to_bytes(len(first), "big")
                if isinstance(dest, list):
                    value = dest[j]
                else:
                    value = (int.from_bytes(dest, "big") + j).to_bytes(len(dest), "big")
                out[key] = value.decode("utf-16-be", "replace")
    return out


TEXT_MARKS = ("highlight", "underline", "strikeout", "squiggly")


def pdf_boxes(rect, quads):
    boxes = []
    for i in range(0, len(quads) - 7, 8):
        xx, yy = quads[i : i + 8 : 2], quads[i + 1 : i + 8 : 2]
        boxes.append([min(xx), min(yy), max(xx), max(yy)])
    return boxes or ([rect] if len(rect) == 4 else [])


PDF_OBJECT = re.compile(rb"(\d+)\s+(\d+)\s+obj\b(.*?)endobj", re.S)


def pdf_trailer(data):
    # Ignore trailer-like strings within objects, including page content streams.
    trailer = {}

    def read_gap(gap):
        for t in re.finditer(rb"\btrailer\s*(?=<<)", gap):
            trailer.update(as_dict(next(values(pdf_tokens(gap[t.end() :])), {})))

    end = 0
    for m in PDF_OBJECT.finditer(data):
        read_gap(data[end : m.start()])
        end = m.end()
        head = m[3].split(b"stream", 1)[0]
        if re.search(rb"/Type\s*/XRef\b", head):
            d = as_dict(next(values(pdf_tokens(head)), {}))
            if d.get("/Type") == "/XRef":
                trailer.update(d)
    read_gap(data[end:])
    return trailer


def parse_pdf(data, path, stdlib, trailer=None):
    if b"%PDF-" not in data[:1024] or b"%%EOF" not in data[-2048:]:
        raise ValueError("truncated_pdf")
    trailer = pdf_trailer(data) if trailer is None else trailer
    budget = 64000000
    objects, streams, issues = {}, {}, []

    def resolve(obj):
        return objects.get(obj[0]) if isinstance(obj, tuple) else obj

    def dictionary(ref):
        obj = resolve(ref)
        return obj if isinstance(obj, dict) else {}

    def numbers(ref):
        seq = resolve(ref)
        if not isinstance(seq, list):
            return []
        try:
            vals = [float(resolve(v)) for v in seq]
            return (
                [int(v) if v.is_integer() else v for v in vals]
                if all(map(math.isfinite, vals))
                else []
            )
        except (TypeError, ValueError, OverflowError):
            return []

    pending = {}
    for m in PDF_OBJECT.finditer(data):
        num = int(m[1])
        parts = re.split(rb"\bstream\r?\n|\bstream\r", m[3], 1)
        objects[num] = next(values(pdf_tokens(parts[0])), None)
        if len(parts) > 1:
            pending[num] = (int(m[2]), parts[1].rsplit(b"endstream", 1)[0])

    key = None
    if isinstance(trailer.get("/Encrypt"), (tuple, dict)):
        key = empty_key(dictionary(trailer["/Encrypt"]), resolve(trailer["/ID"])[0])
    for num, (gen, raw) in pending.items():
        obj = dictionary((num,))
        if key and obj.get("/Type") != "/XRef":
            size = resolve(obj.get("/Length"))
            if not isinstance(size, int) or size < 0:
                size = len(raw.rstrip(b"\r\n"))
            raw = decrypt_stream(key, num, gen, raw, size)
        filters = obj.get("/Filter", []) if isinstance(obj, dict) else []
        if isinstance(filters, str):
            filters = [filters]
        if isinstance(obj, dict) and obj.get("/Subtype") == "/Image":
            continue
        try:
            for filt in filters:
                if filt in ("/ASCII85Decode", "/A85"):
                    b85 = raw.strip()
                    if b85.endswith(b"~>") and not b85.startswith(b"<~"):
                        b85 = b"<~" + b85
                    raw = base64.a85decode(b85, adobe=True)
                elif filt in ("/ASCIIHexDecode", "/AHx"):
                    raw = bytes.fromhex(raw.strip().rstrip(b">").decode("ascii"))
                elif filt in ("/FlateDecode", "/Fl"):
                    raw = zlib.decompressobj().decompress(raw, budget + 1)
                    require(len(raw) <= budget, "PDF stream limit")
                else:
                    raise ValueError("unsupported PDF filter")
        except (ValueError, zlib.error):
            issues.append("stream_decode_error")
            continue
        budget -= len(raw)
        require(budget >= 0, "PDF stream limit")
        streams[num] = raw
        if isinstance(obj, dict) and obj.get("/Type") == "/ObjStm":
            try:
                first = int(obj["/First"])
                idx = list(map(int, raw[:first].split()))
                if not 0 < first < len(raw) or not idx or len(idx) % 2:
                    raise ValueError("invalid index")
                for k, off in zip(idx[::2], idx[1::2]):
                    if not 0 <= off < len(raw) - first:
                        raise ValueError("invalid offset")
                    objects[k] = next(values(pdf_tokens(raw[first + off :])))
            except (
                KeyError,
                ValueError,
                TypeError,
                OverflowError,
                StopIteration,
                RecursionError,
            ):
                issues.append("invalid_object_stream")
    meta, marks, pages, columns = {}, [], [], []
    for i in re.findall(rb"/Info\s+(\d+)\s+\d+\s+R", data):
        d = dictionary((int(i),))
        for field in [
            "Title",
            "Author",
            "Subject",
            "Keywords",
            "CreationDate",
            "DOI",
            "ModDate",
        ]:
            if d.get("/" + field):
                meta[field.lower()] = pdfstr(resolve(d["/" + field]))
    if key:
        meta.clear()
    tree, seen = [], set()

    def descend(node, inherited):
        d = resolve(node)
        if not isinstance(d, dict) or id(d) in seen:
            return
        seen.add(id(d))
        params = {
            **inherited,
            **{k: d[k] for k in ["/MediaBox", "/Resources", "/Rotate"] if k in d},
        }
        if d.get("/Type") == "/Page":
            tree.append({**params, **d})
        for child in resolve(d.get("/Kids")) or []:
            descend(child, params)

    for d in objects.values():
        if isinstance(d, dict) and d.get("/Type") == "/Catalog":
            descend(d.get("/Pages"), {})
    if not tree:
        tree = [
            d
            for d in objects.values()
            if isinstance(d, dict) and d.get("/Type") == "/Page"
        ]
        issues.append("page_order_unverified")
    if not tree:
        raise ValueError("no_page_tree")
    has_content = False
    for p, d in enumerate(tree, 1):
        media = numbers(d.get("/MediaBox"))
        if len(media) != 4:
            media = [0, 0, 612, 792]
        contents = d.get("/Contents")
        refs = resolve(contents) if isinstance(resolve(contents), list) else [contents]
        spans, maps = [], {}
        resources = dictionary(d.get("/Resources"))
        for name, ref in dictionary(resources.get("/Font")).items():
            font = dictionary(ref)
            to = font.get("/ToUnicode")
            if isinstance(to, tuple):
                try:
                    maps[name] = cmap_for(streams[to[0]])
                except Exception:
                    issues.append("unsupported_cmap")
            elif font.get("/Subtype") == "/Type0":
                issues.append("missing_cmap")
        for ref in refs:
            if isinstance(ref, tuple):
                try:
                    has_content |= bool(streams[ref[0]].strip())
                    spans.extend(pdf_lines(streams[ref[0]], maps))
                except Exception:
                    issues.append("unsupported_page_stream")
        rows, two = ordered(spans, media[2] - media[0])
        if two:
            columns.append(p)
        pages.append("\n".join(s[2] for s in rows))
        for index, ref in enumerate(resolve(d.get("/Annots")) or []):
            a = resolve(ref)
            if not isinstance(a, dict):
                issues.append("missing_annotation_object")
                continue
            subtype = a.get("/Subtype", "/Other")[1:]
            rect = numbers(a.get("/Rect"))
            if len(rect) == 4:
                x0, y0, x1, y1 = rect
                rect = [min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)]
            marks.append(dict(page=p, rect=rect, kind=subtype))
    backend = "stdlib"
    return dict(
        text="\f".join(pages),
        annotations=marks,
        metadata=meta,
        issues=sorted(set(issues)),
        two_column_pages=columns,
        backend=backend,
        empty_pages=[i for i, s in enumerate(pages, 1) if not s.strip()],
    )


PDF_BACKENDS = {
    "fitz": """import fitz
doc=fitz.open(p)
if doc.needs_pass and not doc.authenticate(''): raise ValueError('locked')
pages=[x.get_text('text') for x in doc]""",
    "pdftotext": None,
    "pypdf": """from pypdf import PdfReader
doc=PdfReader(p)
if doc.is_encrypted and not doc.decrypt(''): raise ValueError('locked')
pages=[x.extract_text() or '' for x in doc.pages]""",
    "pdfminer": "from pdfminer.high_level import extract_text\npages=extract_text(p).split('\\f')",
    "pdfplumber": "import pdfplumber\npages=[x.extract_text() or '' for x in pdfplumber.open(p,password='').pages]",
}


BAD_GLYPH = re.compile(r"�|\(cid:\d+\)")
UNSAFE_CONTROL = re.compile(r"[\x00-\x08\x0e-\x1f]")
MIN_READABLE = 20


def clean(s):
    return any(c.isalnum() for c in s) and not (
        BAD_GLYPH.search(s) or UNSAFE_CONTROL.search(s)
    )


def extract_pdf(path, stdlib_only=False):
    path = readable(path)
    raw = path.read_bytes()
    try:
        trailer = pdf_trailer(raw)
    except (ValueError, TypeError, RecursionError):
        # A malformed trailer must not allow an unchecked stdlib decode.
        trailer = None
    locked = isinstance((trailer or {}).get("/Encrypt"), (tuple, dict))
    images = len(re.findall(rb"/Subtype\s*/Image\b", raw))
    issues = []
    attempts = []
    text = ""
    engine = "none"
    base = {}
    best_fallback = None

    def consider(out, name):
        nonlocal text, engine, best_fallback
        if clean(out):
            text, engine = out, name
            return True
        readable, lost = BAD_GLYPH.subn("", out)
        count = sum(c.isalnum() for c in readable)
        if count >= MIN_READABLE and lost * 10 < count + lost:
            score = (count, -lost)
            if best_fallback is None or score > best_fallback[0]:
                best_fallback = score, name, UNSAFE_CONTROL.sub("", out)
        return False

    if b"%%EOF" not in raw[-2048:] or b"%PDF-" not in raw[:1024]:
        issues.append("truncated_pdf")
    else:
        # Prefer a clean deterministic extraction. Optional readers repair unsupported layouts.
        try:
            base = parse_pdf(raw, path, True, trailer)
            attempts.append("stdlib")
            if base["text"]:
                consider(base["text"], "stdlib")
        except Exception as exc:
            issues.append("stdlib:" + type(exc).__name__)
        incomplete = bool(
            {"missing_cmap", "unsupported_cmap", "unsupported_page_stream"}
            .intersection(base.get("issues", []))
        )
        if (not text or incomplete) and not stdlib_only:
            # A clean prefix is a fallback, not proof of a complete decode.
            partial = (text, engine)
            text = ""
            for name, script in PDF_BACKENDS.items():
                cmd = ["pdftotext", "-enc", "UTF-8", str(path), "-"]
                if script:
                    cmd = [
                        sys.executable,
                        "-I",
                        "-B",
                        "-c",
                        "import sys\np=sys.argv[1]\n"
                        + script
                        + "\nsys.stdout.buffer.write('\\f'.join(pages).encode())",
                        str(path),
                    ]
                attempts.append(name)
                try:
                    out = subprocess.run(
                        cmd, capture_output=True, check=True, timeout=30
                    ).stdout.decode("utf8", errors="replace")
                    if incomplete and clean(out) and sum(c.isalnum() for c in out) < MIN_READABLE:
                        continue
                    if consider(out, name):
                        break
                except (subprocess.SubprocessError, OSError):
                    pass
            if not text and partial[0] and (
                not best_fallback or best_fallback[0][0] <= sum(c.isalnum() for c in partial[0])
            ):
                text, engine = partial
        issues.extend(base.get("issues", []))
    status = "ok"
    if not text and best_fallback:
        _, engine, text = best_fallback
        issues.append("partial_glyph_loss")
    elif not text and (locked or "truncated_pdf" in issues or not images):
        status = "corrupt_or_encrypted"
    elif images and sum(c.isalnum() for c in text) < min(
        MIN_READABLE, max(8, images * 3)
    ):
        status = "unextractable_scan_layer"
    # Stream exporters terminate pages. Page-list backends only join them.
    if engine in ("pdftotext", "pdfminer"):
        text = text.rstrip("\r\n \t")
        n = text.count("\f") + 1
        real_blank = (
            n in base.get("empty_pages", []) and n == base["text"].count("\f") + 1
        )
        if not real_blank:
            text = text.removesuffix("\f")
    pages = (
        [(i, p.splitlines()) for i, p in enumerate(text.split("\f"), 1)]
        if status == "ok"
        else []
    )
    meta = base.get("metadata") or {}

    if status == "ok" and any(not any(s.strip() for s in ls) for _, ls in pages):
        issues.append("empty_pdf_page")
    return dict(
        pages=pages,
        metadata=meta,
        status=status,
        extractor=engine,
        issues=issues,
        encrypted=locked,
        attempts=attempts,
        two_column_pages=base.get("two_column_pages") or [],
        annotations=base.get("annotations") or [],
    )


WRAPS = (
    "schema",
    "json_schema",
    "output_schema",
    "result_schema",
    "result_json",
    "response_schema",
    "result_json_schema",
)
TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "integer": int,
    "number": (int, float),
    "null": type(None),
}
KEYS = set(
    "type properties required enum const nullable anyOf oneOf allOf items additionalProperties $schema $defs definitions $ref pattern minimum maximum minItems maxItems minLength maxLength title default description examples format".split()
)


def contract(case):
    v = case.get("output_contract")
    notes = (
        ["text_spec: review original instructions"] if "text_spec" in as_dict(v) else []
    )
    for _ in range(16):
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                break
        if not isinstance(v, dict) or not v:
            break
        inner = None
        for k in WRAPS:
            x = v.get(k)
            if isinstance(x, str) and x.lstrip().startswith("{"):
                try:
                    x = json.loads(x)
                except ValueError:
                    continue
            if isinstance(x, dict) and (set(x) & (KEYS | set(WRAPS)) or "summary" in x):
                inner = x.copy()
                for key in ("$defs", "definitions"):
                    if key in v:
                        inner[key] = {**as_dict(v[key]), **as_dict(x.get(key))}
                break
        if inner is not None:
            v = inner
            continue
        if set(v) == {"result_json"} and v["result_json"] == "result.json":
            break
        if (
            "properties" in v
            or "$ref" in v
            or v.get("type") == "object"
            or "anyOf" in v
            or "allOf" in v
            or "oneOf" in v
        ):
            if isinstance(v.get("properties"), dict):
                v = {**v, "properties": {
                    k: {"type": t} if isinstance(t, str) and t in TYPES else t
                    for k, t in v["properties"].items()
                }}
            return v, notes
        props = {
            k: {"type": t} for k, t in v.items() if isinstance(t, str) and t in TYPES
        }
        props.update({
            k: t for k, t in v.items()
            if k not in KEYS and isinstance(t, dict) and set(t) & KEYS
        })
        if props:
            return (
                dict(
                    type="object", properties=props, required=as_list(v.get("required")),
                    **{k: v[k] for k in ("$defs", "definitions", "additionalProperties") if k in v}
                ),
                notes,
            )
        break
    if v:
        notes.append("text_spec: review original instructions")
    return load(ROOT / "schemas/result_fallback.schema.json"), notes


def deref(s, root):
    seen = set()
    while "$ref" in s:
        ref = s["$ref"]
        require(ref.startswith("#/") and ref not in seen, "unsupported reference")
        seen.add(ref)
        item = root
        for k in ref[2:].split("/"):
            name = k.replace("~1", "/").replace("~0", "~")
            item = item[int(name)] if isinstance(item, list) else item[name]
        s = {**item, **{k: v for k, v in s.items() if k != "$ref"}}
    return s


def validate_against_contract(value, schema, notes=None, *, root=None):
    def validate(v, s, path):
        if isinstance(s, bool):
            return [] if s else [path + " prohibited"]
        s = deref(s, schema if root is None else root)
        if notes is not None:
            for k in sorted(set(s) - KEYS):
                if "annotation " + k not in notes:
                    notes.append("annotation " + k)
        if v is None and s.get("nullable"):
            return []
        errors = []
        for key in ("anyOf", "oneOf", "allOf"):
            if key in s:
                xs = [not validate(v, b, path) for b in s[key]]
                if not dict(anyOf=any(xs), oneOf=sum(xs) == 1, allOf=all(xs))[key]:
                    errors.append(path + " " + key)
        if "enum" in s and v not in s["enum"] or "const" in s and v != s["const"]:
            errors.append(path + " enum/const")
        ty = s.get("type")
        if ty and not any(
            t in TYPES
            and isinstance(v, TYPES[t])
            and not (isinstance(v, bool) and t in ("number", "integer"))
            for t in (ty if isinstance(ty, list) else [ty])
        ):
            return errors + [path + " type"]
        if isinstance(v, dict):
            props = as_dict(s.get("properties"))
            errors.extend(
                path + "." + k + " required"
                for k in as_list(s.get("required"))
                if k not in v
            )
            for k, x in v.items():
                child = props[k] if k in props else s.get("additionalProperties", True)
                if child is not True:
                    errors += validate(x, child, path + "." + k)
        elif isinstance(v, list) and "items" in s:
            for i, x in enumerate(v):
                errors += validate(x, s["items"], path + f"[{i}]")
        if isinstance(v, str) and s.get("pattern") and not re.search(s["pattern"], v):
            errors.append(path + " pattern")
        if isinstance(v, (str, list, int, float)):
            n = len(v) if isinstance(v, (str, list)) else v
            low, high = (
                ("minLength", "maxLength")
                if isinstance(v, str)
                else (
                    ("minItems", "maxItems")
                    if isinstance(v, list)
                    else ("minimum", "maximum")
                )
            )
            if (s.get(low) is not None and n < s[low]) or (
                s.get(high) is not None and n > s[high]
            ):
                errors.append(path + " bounds")
        return errors

    return validate(value, schema, "$")


def status_of(schema, success):
    root = deref(schema, schema)
    props = as_dict(root.get("properties"))
    if "allOf" in root and "status" not in prune_for_schema({"status": ""}, schema):
        return None
    if "status" not in props and root.get("additionalProperties") is False:
        return None
    s = deref(as_dict(props.get("status")), schema)
    words = (
        (
            "complete",
            "completed",
            "ok",
            "success",
            "succeeded",
            "done",
            "完成",
            "已完成",
        )
        if success
        else (
            "partial",
            "incomplete",
            "partial_success",
            "in_progress",
            "partial_complete",
            "partially_completed",
            "needs_review",
            "pending",
            "limited",
            "degraded",
            "failed",
            "部分完成",
            "未完成",
        )
    )
    choices = as_list(s.get("enum"))[:]
    if "const" in s:
        choices.append(s["const"])
    for branch in as_list(s.get("anyOf")) + as_list(s.get("oneOf")):
        b = deref(branch, schema)
        choices.extend(as_list(b.get("enum")))
        if "const" in b:
            choices.append(b["const"])
    return next(
        (x for word in words for x in choices if str(x).lower() == word), words[0]
    )


def with_status(obj, schema, success):
    result = dict(obj)
    state = status_of(schema, success)
    if state is not None:
        result["status"] = state
    return result


def downgrade(obj, schema, errors):
    result = with_status(obj, schema, False)
    for k in ("uncertainty", "change_records"):
        if isinstance(result.get(k), list):
            result[k] = result[k] + [
                "blocking_issues " + str(e)[:250] for e in errors[:20]
            ]
    pruned = prune_for_schema(result, schema)
    # A closed contract may require object-valued uncertainty entries.
    if validate_against_contract(pruned, schema):
        return prune_for_schema(with_status(obj, schema, False), schema)
    return pruned


def xlsx(path):
    def xml(k):
        return ET.fromstring(z.read(k))

    def content(x):
        return "".join(t.text or "" for t in x.iterfind(".//{*}t"))

    with zipfile.ZipFile(path) as z:
        shared = (
            [content(x) for x in xml("xl/sharedStrings.xml")]
            if "xl/sharedStrings.xml" in z.namelist()
            else []
        )
        dates = set()
        if "xl/styles.xml" in z.namelist():
            styles = xml("xl/styles.xml")
            custom = {
                x.get("numFmtId"): re.sub(
                    r'\[[^]]*\]|"[^"]*"|\\.', "", x.get("formatCode") or ""
                )
                for x in styles.findall(".//{*}numFmt")
            }
            for i, x in enumerate(styles.findall("{*}cellXfs/{*}xf")):
                f = x.get("numFmtId") or "0"
                if int(f) in [*range(14, 23), 45, 46, 47] or re.search(
                    "[ymdhs]", custom.get(f) or "", re.I
                ):
                    dates.add(i)
        for k in sorted(z.namelist()):
            if not re.match(r"xl/worksheets/[^/]+\.xml$", k):
                continue
            rows = []
            for r in xml(k).iterfind(".//{*}row"):
                row = []
                for c in r.findall("{*}c"):
                    col = 0
                    for a in re.findall("[A-Z]", c.get("r") or ""):
                        col = 26 * col + ord(a) - 64
                    row += [""] * (min(16384, col) - 1 - len(row))
                    v = c.findtext("{*}v") or ""
                    t = c.get("t") or "n"
                    if t == "inlineStr":
                        v = content(c)
                    elif t == "s" and v:
                        v = shared[int(v)]
                    elif t == "n" and v and int(c.get("s") or 0) in dates:
                        v = (
                            (
                                datetime.datetime(1899, 12, 30)
                                + datetime.timedelta(days=float(v))
                            )
                            .isoformat()
                            .removesuffix("T00:00:00")
                        )
                    row.append(v)
                rows.append(row)
            yield Path(k).stem, rows


ABSTRACT_LABEL = re.compile(
    r"^(Methods?|Results?|Background|Conclusion|目的|方法|结果)[:：]", re.I
)
MISSING = {"", "NA", "N/A", "NaN", "ND", "NULL"}


class TraceLogger:
    def __init__(self, w):
        self.work = w

    def log(self, *args, **kw):
        trace(self.work, *args, **kw)


def chunks(a, pages):
    previous = None
    bridges = []
    for b in paragraph_chunks(a, pages):
        yield b
        if (previous and previous["page"] == b["page"]
                and previous["section"] == b["section"]
                and previous["line_end"] + 1 < b["line_start"]
                and not any("|" in x["text"] for x in (previous, b))
                and not any(x["code"] or x["in_references"] for x in (previous, b))):
            start, end = previous["line_start"], b["line_end"]
            bridges.append({
                **previous, "line_end": end, "same_page": True,
                "anchor": f"[{b['asset_id']}:{b['section']}:p{b['page']}:adjacent:l{start}-l{end}]",
                "text": previous["text"] + "\n\n" + b["text"],
                "members": [previous["anchor"], b["anchor"]],
            })
        previous = b
    yield from bridges


def paragraph_chunks(a, pages):
    asset = a if isinstance(a, dict) else {}
    a = asset.get("asset_id", a)
    section = "Body"
    refs = False
    para = 0
    fence = ""
    for page, ls in pages:
        buf = []

        def block(end):
            nonlocal para
            para += 1
            start = end - len(buf) + 1
            anchor = f"[{a}:{section}:p{page}:para{para}:l{start}-l{end}]"
            out = dict(
                asset_id=a,
                section=section,
                page=page,
                para=para,
                line_start=start,
                line_end=end,
                anchor=anchor,
                text="\n".join(buf),
                in_references=refs,
                code=bool(fence),
            )
            buf.clear()
            return out

        for n, line in enumerate(ls, 1):
            t = line.strip()
            if fence:
                buf.append(line)
                if t.startswith(fence):
                    yield block(n)
                    fence = ""
                continue
            title = (
                re.sub(r"^(?:#+\s*|\\(?:sub)*section\*?\{)", "", t)
                .rstrip("}")
                .replace(":", "：")
            )
            ref = bool(
                re.fullmatch(
                    r"(?:\d+[. ]+)?(?:references|bibliography|works cited|参考文献)[:：]?",
                    title,
                    re.I,
                )
            )
            head = ref or (
                leaves_references(title, t)
                if refs
                else (
                    len(t) <= 100
                    and not ABSTRACT_LABEL.match(t)
                    and (
                        t.startswith(("#", "\\section"))
                        or BODY_HEADING.match(title)
                        and not re.search(r"[。.]$|[=<>%]", title)
                        or re.fullmatch(
                            r"(?:\d+[. ]+)?(?:abstract|introduction|background|ethics|tables?|摘要|引言|讨论|结论)",
                            title,
                            re.I,
                        )
                    )
                )
            )
            if (
                (buf and ("|" in buf[-1]) != ("|" in t))
                or not t
                or head
                or refs
                or t.startswith(("~~~", "```"))
            ):
                if buf:
                    yield block(n - 1)
                if not t:
                    continue
                if head:
                    section = "References" if ref else title.replace("]", "")
                    if asset:
                        asset.setdefault("sections", []).append(section)
                    refs = ref
                    continue
                if t.startswith(("~~~", "```")):
                    fence = t[:3]
            buf.append(line)
        if buf:
            yield block(len(ls))


def bibtex(s, issues):
    macros = {}
    for part in re.split(
        r"(?m)(?=^[ \t]*@[a-zA-Z]+\s*[{(])|(?<=[})])(?=[ \t]*@[a-zA-Z]+\s*[{(])", s
    ):
        if not part.strip() or part.lstrip().startswith("%"):
            continue
        if "@" not in part:
            issues.append("malformed_bib")
            continue
        head = re.search(r"@(\w+)\s*[{(]", part)
        if not head:
            issues.append("malformed_bib")
            continue
        kind = head[1].lower()
        if kind in ("comment", "preamble"):
            continue
        j = head.end()
        row = {} if kind == "string" else {"type": kind, "raw": part.strip()}

        def skip():
            nonlocal j
            while j < len(part) and part[j].isspace():
                j += 1

        try:
            if kind != "string":
                k = part.index(",", j)
                row["key"] = part[j:k].strip()
                j = k + 1
            while True:
                skip()
                if part[j] in "})":
                    break
                m = re.compile(r"([A-Za-z0-9_.:/-]+)\s*=\s*").match(part, j)
                require(m, "bad field")
                name = m[1].lower()
                j = m.end()
                val = ""
                while True:
                    skip()
                    c = part[j]
                    if c in '{"':
                        j += 1
                        k = j
                        depth = int(c == "{")
                        while True:
                            ch = part[j]
                            if ch == "\\":
                                j += 2
                                continue
                            if ch == "{":
                                depth += 1
                            if ch == "}":
                                depth -= 1
                            if depth == 0 and ch == ("}" if c == "{" else '"'):
                                break
                            j += 1
                        val += part[k:j]
                        j += 1
                    else:
                        m = re.compile(r"[^,}()\s#]+").match(part, j)
                        require(m, "bad value")
                        val += macros.get(m[0].lower(), m[0])
                        j = m.end()
                    skip()
                    if part[j] != "#":
                        break
                    j += 1
                row[name] = val
                if kind == "string":
                    macros[name] = val
                if part[j] == ",":
                    j += 1
            if kind != "string":
                yield row
        except (ValueError, IndexError):
            issues.append("malformed_bib " + str(row.get("key") or "?"))


def bibliography(s, ext, issues):
    if ext == ".bib":
        yield from bibtex(s, issues)
        return
    if ext == ".json":

        def records(x):
            if isinstance(x, list):
                for v in x:
                    yield from records(v)
            if isinstance(x, dict):
                if set(x) & {
                    "title",
                    "DOI",
                    "doi",
                    "author",
                    "authors",
                    "authorString",
                    "pmid",
                    "articleTitle",
                }:
                    yield {
                        **x,
                        "raw": dump(x),
                        "key": x.get("id") or x.get("DOI") or x.get("doi"),
                    }
                else:
                    for k, v in x.items():
                        if k not in TAX["skip"]:
                            yield from records(v)

        yield from records(json.loads(s))
        return
    for part in re.split(r"(?m)^ER\s*-.*$|\r?\n\s*\r?\n", s):
        if not part.strip():
            continue
        item = defaultdict(list)
        key = ""
        for line in part.splitlines():
            m = re.match(r"(?:%(\S)|([A-Z0-9]{2,5})\s*[-:])\s*(.*)", line)
            if m:
                key = m[1] or m[2]
                item[key].append(m[3])
            elif key:
                item[key][-1] += "\n" + line
        if not item:
            issues.append("malformed_record")
            continue
        row = dict(raw=part.strip(), fields=dict(item))
        for field, names in dict(
            key="ID PMID F",
            author="AU FAU A1 A",
            title="TI T1 T",
            year="PY Y1 DP D",
            doi="DO R LID",
            abstract="AB X",
        ).items():
            row[field] = next(
                ("; ".join(item[k]) for k in names.split() if item.get(k)), ""
            )
        yield row


def sqltables(p):
    url = readable(p).as_uri() + "?mode=ro"
    try:
        db = sqlite3.connect(url + "&immutable=1", uri=True)
    except sqlite3.Error:
        db = sqlite3.connect(url, uri=True)
    try:
        for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ):
            q = '"' + name.replace('"', '""') + '"'
            yield (
                name,
                [[c[1] for c in db.execute("PRAGMA table_info(" + q + ")")]]
                + [
                    ["" if v is None else str(v) for v in r]
                    for r in db.execute("SELECT * FROM " + q)
                ],
            )
    finally:
        db.close()


RULES = load(ROOT / "config/patent_family_and_license_rules.yaml")
TAX = load(ROOT / "config/evidence_and_audit_taxonomy.yaml")
FAULTS = re.compile(TAX["faults"], re.I)
getcontext().prec = 28

# BEGIN PORTABLE
PRIVATE_RAW_KEYS = frozenset(
    {
        "file",
        "file_paths",
        "path",
        "local_path",
        "attachment",
        "attachments",
        "abs_path",
        "local_uri",
    }
)


def strip_private_raw_fields(obj):
    if isinstance(obj, dict):
        return {
            k: strip_private_raw_fields(v)
            for k, v in obj.items()
            if k.casefold().replace("-", "_") not in PRIVATE_RAW_KEYS
        }
    if isinstance(obj, list):
        return [strip_private_raw_fields(x) for x in obj]
    return obj


sanitize_work_raw = strip_private_raw_fields


def many(x):
    return x if isinstance(x, list) else [x] if x is not None and x != "" else []


def txt(x):
    if isinstance(x, list):
        return " ".join(map(txt, x))
    if isinstance(x, dict):
        return txt(list(x.values()))
    return "" if x is None else str(x)


def truth(x):
    return txt(x).lower().strip() in {"yes", "1", "true", "y"}


def date_ok(x):
    try:
        return datetime.date.fromisoformat(x)
    except (ValueError, TypeError):
        return None


def prose(obj):
    if isinstance(obj, str):
        yield obj
    if isinstance(obj, list):
        for v in obj:
            yield from prose(v)
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k not in TAX["skip"] and not k.endswith("_quote"):
                yield from prose(v)


def overclaim_scan(value):
    hits = []
    for s in prose(value):
        for clause in re.split(
            r"[。；;！？!?\n.]|但|然而|\b(?:but|however|yet)\b", s, flags=re.I
        ):
            previous_end = 0
            negated = False
            for m in re.finditer(TAX["overclaim"], clause, re.I):
                gap = clause[previous_end:m.start()]
                # Only a coordinated list inherits the previous item's scope.
                continuation = re.fullmatch(
                    r"\s*(?:判定|结论)?\s*(?:(?:[，、,]|以及|并且|或|和|与|\band\b|\bor\b)\s*)+"
                    r"(?:(?:an?|the)\s+)?", gap, re.I
                )
                tail = re.split(r"[，、,]|(?:同时|并已)|\b(?:and|or)\b", gap, flags=re.I)[-1]
                negated = bool(
                    (negated and continuation)
                    or re.search(TAX["negative"], tail[-24:], re.I)
                    or re.search(
                        r"(?:\bdoes\s+not\s+constitute\b|不承担|不构成|不提供|不负责)"
                        r"(?:(?!确认|已完成|提供|保证|宣称|\b(?:provide|confirm|is)\b).)*$",
                        tail, re.I,
                    )
                )
                if not negated:
                    hits.append(m[0])
                previous_end = m.end()
    return hits


# END PORTABLE


def prune_for_schema(value, spec, root=None):
    if root is None:
        root = spec
    if not isinstance(spec, dict):
        return value
    spec = deref(spec, root)
    for branch in spec.get("allOf", []):
        value = prune_for_schema(value, branch, root)
    for k in ("anyOf", "oneOf"):
        for branch in spec.get(k, []):
            x = prune_for_schema(value, branch, root)
            if not validate_against_contract(x, branch, root=root):
                value = x
                break
    if isinstance(value, dict):
        props = spec.get("properties", {})
        extra = spec.get("additionalProperties", True)
        return {
            k: prune_for_schema(v, props.get(k, extra), root)
            for k, v in value.items()
            if k in props or extra is not False
        }
    if isinstance(value, list):
        return [prune_for_schema(v, spec.get("items"), root) for v in value]
    return value


def inventory(w):
    inv = load(w / "patent_inventory.json")
    roots = [absolute(inv[k]) for k in ("input", "work", "output")]
    separate(*roots)
    require(roots[1] == w, "wrong batch")
    _batch_roots.update(roots)
    return inv


def check_schema(v, name):
    errors = validate_against_contract(
        v, load(ROOT / "schemas" / (name + ".schema.json"))
    )
    require(not errors, str(errors[:6]))


def check_io(a, inv):
    require(
        a.case.resolve() == Path(inv["case"]) and a.output == Path(inv["output"]),
        "wrong IO roots",
    )


def cross_page_chunks(blocks):
    for x, y in zip(blocks, blocks[1:]):
        if (
            x.get("same_page") or y.get("same_page")
            or y["page"] != x["page"] + 1
            or any(b["in_references"] or b["code"] for b in (x, y))
            or x["section"] != y["section"]
        ):
            continue
        yield {
            **x,
            "anchor": f"[{x['asset_id']}:{x['section']}:p{x['page']}-p{y['page']}:cross_page:l{x['line_start']}-l{y['line_end']}]",
            "text": x["text"] + "\f" + y["text"],
            "cross_page": True,
            "members": [x["anchor"], y["anchor"]],
        }
