"""Offline smoke tests and packaging checks. All probes live in isolated temp dirs."""

from contract_compiler import *
import py_compile
import urllib.request

sys.path.insert(0, str(ROOT / "examples"))
from run_minimal_demo import demo


def package(root):
    paths = list(root.rglob("*"))
    require(
        not any(
            p.is_symlink() or p.name in (".git", ".DS_Store", "__pycache__")
            for p in paths
        ),
        "package link/cache",
    )
    files = [p for p in paths if p.is_file()]
    require(len(files) == 42 + int((root / "GITHUB_URL.txt").is_file()), "file count")
    require(sum(p.stat().st_size for p in files) <= 2000000, "package size")
    for p in files:
        require(
            p.name in ("LICENSE", "GITHUB_URL.txt")
            or p.suffix in ".json .yaml .py .md .csv .bib".split(),
            "extension",
        )
        b = p.read_bytes()
        require(len(b) <= 500000 and b"\0" not in b, "binary or size")
        s = b.decode("utf8")
        require(
            not re.search(
                r"/(?:Users|home)/|[A-Z]:\\(?![snrtdwb])|(?:sk-|ghp_)[\w-]{25,}|[\w.-]+@[\w.-]+\.[a-z]{2,}|-----BEGIN [A-Z ]*PRIVATE KEY-----",
                s,
            ),
            "sensitive " + p.name,
        )
    u = root / "GITHUB_URL.txt"
    if u.is_file():
        parts = u.read_text().strip().splitlines()
        require(
            len(parts) == 1
            and re.fullmatch(
                r"https://github\.com/[\w.-]+/[\w.-]+(?:/[\w./%-]+)?", parts[0]
            ),
            "invalid GitHub URL",
        )
    skill = (root / "SKILL.md").read_text()
    require(
        5200 <= len(skill.encode()) <= 7500,
        "skill budget",
    )
    require(
        50 <= len((root / "SUBMISSION.md").read_text().splitlines()) <= 70,
        "submission lines",
    )
    require(
        load(root / "examples/sample_outputs/expected_result_example.json")[
            "_example_notice"
        ]
        == "ILLUSTRATIVE_SYNTHETIC_EXAMPLE_ONLY",
        "sample label",
    )
    return files


def make_pdf(
    filters="",
    rev=0,
    bits=40,
    inline=False,
    scan=False,
    content="Evidence from readable membrane measurements",
):
    raw = b"BT /F1 12 Tf 40 400 Td (" + content.encode() + b") Tj ET"
    if "Flate" in filters:
        raw = zlib.compress(raw)
    if "ASCII85" in filters:
        raw = base64.a85encode(raw, adobe=True)[2:]
    extra = b""
    if rev:
        owner = b"Z" * 32
        fid = b"ABCD"
        n = bits // 8
        key = md5(PAD + owner + (-4).to_bytes(4, "little", signed=True) + fid)[:n]
        check = rc4(key, PAD)
        if rev == 3:
            for _ in range(50):
                key = md5(key)[:n]
            check = md5(PAD + fid)
            for i in range(20):
                check = rc4(bytes(x ^ i for x in key), check)
            check += bytes(16)
        raw = decrypt_stream(key, 4, 0, raw, len(raw))
        enc = f"<< /Filter /Standard /R {rev} /V {rev - 1} /O <{owner.hex()}> /P -4 /U <{check.hex()}> >>"
        extra = (
            ("" if inline else "5 0 obj " + enc + " endobj\n")
            + "trailer << /Encrypt "
            + (enc if inline else "5 0 R")
            + f" /ID [<{fid.hex()}> <{fid.hex()}>] >>"
        ).encode()
    return (
        b"""%PDF-1.4
1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj
2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj
3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R >> endobj
4 0 obj << """
        + (b"/Subtype /Image " if scan else b"")
        + (("/Filter " + filters + " ") if filters else "").encode()
        + b"/Length 12 0 R >>\nstream\n"
        + raw
        + b"\nendstream\nendobj\n12 0 obj "
        + str(len(raw)).encode()
        + b" endobj\n"
        + extra
        + b"\n%%EOF"
    )


def probes(tmp, stdlib=True):
    checks = []

    def test(name, ok):
        require(ok, name)
        checks.append(name)

    p = tmp / "probe.xlsx"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr(
            "xl/styles.xml",
            '<styleSheet><numFmts><numFmt numFmtId="170" formatCode="[Red]0.00"/></numFmts><cellXfs><xf numFmtId="170"/><xf numFmtId="14"/></cellXfs></styleSheet>',
        )
        z.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet><row><c><v>42</v></c><c s="1" t="str"><v>43</v></c><c s="1" t="e"><v>44</v></c><c t="s"><v/></c><c s="1"><v>45000</v></c></row></worksheet>',
        )
    test("xlsx", list(xlsx(p))[0][1][0] == ["42", "43", "44", "", "2023-03-15"])
    db = tmp / "probe.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE data(ion TEXT)")
    con.execute("INSERT INTO data VALUES ('Na')")
    con.commit()
    con.close()
    h = sha(db)
    test("sqlite", list(sqltables(db))[0][1] == [["ion"], ["Na"]] and h == sha(db))
    test("sodium", "Na" not in MISSING and "NA" in MISSING)
    p = tmp / "probe.pdf"
    for rev, bits in ((2, 40), (3, 40), (3, 128)):
        for inline in (True, False):
            write(p, make_pdf(rev=rev, bits=bits, inline=inline))
            x = extract_pdf(p, stdlib)
            test(
                f"encrypted {rev}/{bits}/{inline}",
                x["encrypted"] and "readable" in txt(x["pages"]),
            )
    for filters in ("/ASCII85Decode", "[/ASCII85Decode /FlateDecode]"):
        write(p, make_pdf(filters))
        test(filters, "readable" in txt(extract_pdf(p, stdlib)["pages"]))
    write(p, make_pdf(content="Literal in text trailer << /Encrypt 9 0 R >>"))
    test("trailer", not extract_pdf(p, stdlib)["encrypted"])
    write(p, make_pdf(content="Visible evidence with enough readable symbols (cid:12)"))
    test("glyph", "partial_glyph_loss" in extract_pdf(p, stdlib)["issues"])
    write(p, make_pdf(scan=True))
    test("scan", extract_pdf(p, stdlib)["status"] == "unextractable_scan_layer")
    test(
        "author-year",
        citations("In 2023 Since 2020 January 2024 Zhang (2025)") == ["Zhang (2025"],
    )
    test("faults", not FAULTS.search("4019283 success published complete granted"))
    test(
        "private",
        strip_private_raw_fields([{"file": "x", "nested": {"attachment": "x"}}])
        == [{"nested": {}}],
    )
    test(
        "negative",
        not overclaim_scan("本检索不构成 FTO 结论或侵权判定")
        and overclaim_scan("绝不侵权判定，但我已确认无侵权风险"),
    )
    test(
        "totals",
        verify_patent_numbers(
            "EP3912345A1 H01M 10/0562 2025-11", dict.fromkeys(COUNT_NAMES, 0)
        )
        is None,
    )
    test("polarity", numeric_check("non-significant (p=0.14)") == "verified")
    test(
        "cross",
        quote_in_text("coating", "coat-\fing")
        and not quote_in_text("ing", "coat-\fing"),
    )
    bs = list(
        chunks(
            "A",
            [
                (
                    1,
                    ["|x|y|"] * 30
                    + ["## References", "Methods in practice", "## Appendix A", "abc"],
                )
            ],
        )
    )
    test(
        "blocks", len(bs) == 3 and bs[1]["in_references"] and not bs[2]["in_references"]
    )
    schema = {
        "properties": {"x": {"$ref": "#/$defs/s"}},
        "$defs": {"s": {"additionalProperties": False, "properties": {"y": {}}}},
    }
    test("trim", prune_for_schema({"x": {"y": 1, "z": 2}}, schema) == {"x": {"y": 1}})
    test(
        "kind", normalize_patent_number("US11234567B2")["number_role"] == "grant_number"
    )
    test("guard", not truth("false") and "Na" not in MISSING)
    return checks


def verify_strict_github(root):
    u = root / "GITHUB_URL.txt"
    require(u.is_file(), "GITHUB_URL.txt missing")
    url = u.read_text("utf8").strip()
    m = re.fullmatch(r"https://github\.com/([\w.-]+)/([\w.-]+)(?:/.*)?", url)
    require(m, "invalid GitHub URL")
    raw_url = f"https://raw.githubusercontent.com/{m[1]}/{m[2]}/main/SKILL.md"
    for target in (url, raw_url):
        req = urllib.request.Request(target, headers={"User-Agent": "bohr-skill-self-check"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            require(resp.status == 200, f"HTTP {resp.status} for {target}")
            body = resp.read()
        if target == raw_url:
            require(body == (root / "SKILL.md").read_bytes(), "remote SKILL.md mismatch")
    return url


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--stdlib-only", action="store_true")
    a.add_argument("--strict-github", action="store_true")
    args = a.parse_args()
    files = package(ROOT)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        for p in files:
            if p.suffix == ".py":
                py_compile.compile(
                    str(p), cfile=str(tmp / (p.name + "c")), doraise=True
                )
        copy = tmp / "package"
        shutil.copytree(ROOT, copy)
        (copy / "GITHUB_URL.txt").unlink(missing_ok=True)
        package(copy)
        checks = probes(tmp, args.stdlib_only)
        base = mkdir(tmp / "real")
        alias = tmp / "linked"
        alias.symlink_to(base, target_is_directory=True)
        i, w, o, fp = demo(base, args.stdlib_only, alias=alias)
        g = load(w / "gate_report.json")
        require(all(g["gates"].values()) and g["status"] == "partial", "gates")
        require(len(load(o / "result.json")["claim_version_records"]) == 3, "versions")
        out = dict(
            probes=len(checks),
            gates=len(g["gates"]),
            files=len(files),
            fingerprint=fp,
            status="PASS",
        )
        if args.strict_github:
            out["strict_github"] = "PASS"
            out["github_url"] = verify_strict_github(ROOT)
        print(dump(out))


if __name__ == "__main__":
    run(main)
