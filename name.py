"""
Contractor name validator: JSON nameOfAgency  vs  PDF Contractor Name.
Reads Form-93 PDF with PyMuPDF and compares against JSON 'data' array.
"""

import json
import re
import sys
from pathlib import Path
import fitz  # PyMuPDF  (pip install pymupdf)
from difflib import SequenceMatcher


class ContractorValidator:
    def __init__(self, json_path: str, pdf_path: str):
        self.json_path = json_path
        self.pdf_path  = pdf_path
        self.results   = []

    # ------------------------------------------------------------------ #
    #  Helpers
    # ------------------------------------------------------------------ #
    def normalize_name(self, name: str) -> str:
        if not name:
            return ""
        name = name.lower()
        name = re.sub(r'\s+', ' ', name)
        name = re.sub(r'\blimited\b', 'ltd', name)
        name = re.sub(r'\bprivate\b', 'pvt', name)
        return name.strip()

    def similarity_score(self, a: str, b: str) -> float:
        return SequenceMatcher(None,
                               self.normalize_name(a),
                               self.normalize_name(b)).ratio()

    # ------------------------------------------------------------------ #
    #  JSON loader — entries live in raw["data"]
    # ------------------------------------------------------------------ #
    def load_json_contractors(self) -> list:
        print("📄 Loading JSON data...")
        with open(self.json_path, encoding='utf-8') as f:
            raw = json.load(f)

        entries = raw.get('data', []) if isinstance(raw, dict) else raw
        contractors = [
            {
                'name':      e['nameOfAgency'],
                'voucher':   str(e.get('voucher', '')),
                'grossAmt':  e.get('grossAmt', ''),
                'incomeTax': e.get('incomeTax', ''),
            }
            for e in entries if 'nameOfAgency' in e
        ]
        print(f"✓ Found {len(contractors)} contractors in JSON")
        return contractors

    # ------------------------------------------------------------------ #
    #  PDF loader — block-level extraction with PyMuPDF
    # ------------------------------------------------------------------ #
    def load_pdf_contractors(self) -> list:
        print("📄 Loading PDF data...")

        # ----- filters applied to individual lines within a block --------
        SR_NO_RE  = re.compile(r'^\d{1,3}$')
        AMOUNT_RE = re.compile(r'^[\d,]+$')
        DATE_RE   = re.compile(r'^\d{2}/\d{2}/\d{3,4}$')
        # PAN: 5 ASCII letters + 4 digits + 1 letter; also allow 8-char prefixes
        PAN_RE    = re.compile(r'^[A-Z]{3,10}[\d]{1,6}[A-Z0-9]{0,2}$')
        PAN_SFX   = re.compile(r'^[A-Z0-9]{1,3}$')          # 1-3 char PAN suffix
        # Any line that is only zeroes / Korean / Arabic / Cyrillic / punctuation
        JUNK_RE   = re.compile(
            r'^[\s\d.이0ΟO\u0644\u0627'          # Korean 이, Arabic ل ا
            r'\u0400-\u04FF'                      # Cyrillic block (catches СТАРВ717)
            r']+$'
        )
        SKIP_EXACT = {
            'FORM 93', 'Schedule of DEBITS/CREDITS to Adjusting Account',
            'between Central and State Government / Adjusting Account',
            'with Railways / Adjusting Account with P and T/',
            'Adjusting Account with Defence',
            '[Referred to in paragraph 22.4.4 ]',
            'Division: P.W. (WEST) DIVISION, SATARA',
            'Month & Year : January 2026',
            'Recovery For :', 'Recovery For:',
            'Sr.', 'No.', 'Contractor Name', 'PAN', 'Voucher',
            'Date', 'Gross', 'Amount', 'Income', 'Tax', 'Surcharge',
            'Education', 'Cess', 'Total IT', 'Recover', 'Remark', 'S',
            'P.W. (WEST) DIVISION, SATARA',
        }
        SKIP_PARTIAL = ('Report dated', 'Designed & Developed', 'Page',
                        'Grand Total', 'DIVISION, SATARA Total',
                        'Month & Year')

        def extract_name_from_lines(raw_lines: list) -> str:
            """Keep only contractor-name text from a block's lines."""
            parts = []
            for line in raw_lines:
                if line in SKIP_EXACT:
                    continue
                if any(p in line for p in SKIP_PARTIAL):
                    continue
                if SR_NO_RE.match(line):
                    continue
                if AMOUNT_RE.match(line):
                    continue
                if DATE_RE.match(line):
                    continue
                if PAN_RE.match(line):
                    continue
                if PAN_SFX.match(line) and len(line) <= 2:
                    continue
                if JUNK_RE.match(line):
                    continue
                # Lines that are purely non-ASCII (Cyrillic PAN like СТАРВ717)
                if line and not any(c.isascii() and (c.isalpha() or c in '.,()-') for c in line):
                    continue
                if len(line) > 2:
                    parts.append(line)
            return ' '.join(parts).strip()

        # ----- collect per-block name entries ----------------------------
        doc        = fitz.open(self.pdf_path)
        raw_entries = []   # list of {'name', 'page', 'x0', 'y0', 'is_continuation'}

        for page_num, page in enumerate(doc, 1):
            blocks = page.get_text('blocks')   # (x0,y0,x1,y1,text,bno,btype)
            footer_y = page.rect.height - 30

            for blk in blocks:
                x0, y0, x1, y1, text, *_ = blk

                if y1 < 165 or y0 > footer_y:
                    continue
                # Name column: blocks starting within 36 px of the left margin
                if x0 > 36:
                    continue

                raw_lines = [l.strip() for l in text.split('\n') if l.strip()]
                name = extract_name_from_lines(raw_lines)
                if not name or len(name) < 3:
                    continue

                # A "continuation" block has no leading Sr.No. and starts
                # at x0 > 20 (indented second line of the same cell).
                has_sr_no = bool(raw_lines and SR_NO_RE.match(raw_lines[0]))
                is_continuation = (x0 > 20) and (not has_sr_no)

                raw_entries.append({
                    'name': name, 'page': page_num,
                    'x0': x0, 'y0': y0,
                    'is_continuation': is_continuation,
                })

        # ----- merge continuation lines into the preceding entry ---------
        merged = []
        for entry in raw_entries:
            if entry['is_continuation'] and merged:
                prev = merged[-1]
                # Only merge if on the same page and close vertically (< 30 px gap)
                if prev['page'] == entry['page'] and (entry['y0'] - prev['y0']) < 40:
                    merged[-1] = {**prev, 'name': prev['name'] + ' ' + entry['name']}
                    continue
            merged.append(entry)

        # ----- de-duplicate (keep first occurrence) ----------------------
        seen, unique = set(), []
        for c in merged:
            key = self.normalize_name(c['name'])
            if key not in seen:
                seen.add(key)
                unique.append({'name': c['name'], 'page': c['page']})

        print(f"✓ Found {len(unique)} unique contractor names in PDF")
        return unique

    # ------------------------------------------------------------------ #
    #  Validation
    # ------------------------------------------------------------------ #
    def validate(self, threshold: float = 0.80) -> list:
        print("\n🔍 Starting validation...\n")
        json_contractors = self.load_json_contractors()
        pdf_contractors  = self.load_pdf_contractors()

        pdf_lookup = {self.normalize_name(c['name']): c
                      for c in pdf_contractors}

        results = []
        exact_matches = fuzzy_matches = no_matches = 0

        for jc in json_contractors:
            jname = jc['name']
            jnorm = self.normalize_name(jname)

            if jnorm in pdf_lookup:
                pc = pdf_lookup[jnorm]
                results.append({
                    'status': '✓ EXACT MATCH', 'json_name': jname,
                    'pdf_name': pc['name'], 'voucher_json': jc['voucher'],
                    'match_score': 1.0, 'page': pc['page'],
                })
                exact_matches += 1
                continue

            best_score, best_pc = 0.0, None
            for pc in pdf_contractors:
                s = self.similarity_score(jname, pc['name'])
                if s > best_score:
                    best_score, best_pc = s, pc

            if best_pc and best_score >= threshold:
                results.append({
                    'status': '~ FUZZY MATCH', 'json_name': jname,
                    'pdf_name': best_pc['name'], 'voucher_json': jc['voucher'],
                    'match_score': best_score, 'page': best_pc['page'],
                })
                fuzzy_matches += 1
            else:
                results.append({
                    'status': '✗ NO MATCH', 'json_name': jname,
                    'pdf_name': best_pc['name'] if best_pc else 'N/A',
                    'voucher_json': jc['voucher'],
                    'match_score': best_score,
                    'page': best_pc['page'] if best_pc else 'N/A',
                })
                no_matches += 1

        self.results = results
        self.print_report(exact_matches, fuzzy_matches, no_matches)
        return results

    # ------------------------------------------------------------------ #
    #  Console report
    # ------------------------------------------------------------------ #
    def print_report(self, exact: int, fuzzy: int, no_match: int):
        total = len(self.results)
        if total == 0:
            print("⚠️  No entries found to validate.")
            return

        print("\n" + "="*100)
        print("VALIDATION REPORT: JSON nameOfAgency  vs  PDF Contractor Name")
        print("="*100)
        print(f"\n📊 Summary:")
        print(f"   Total Entries   : {total}")
        print(f"   ✓ Exact Matches : {exact}  ({exact/total*100:.1f}%)")
        print(f"   ~ Fuzzy Matches : {fuzzy}  ({fuzzy/total*100:.1f}%)")
        print(f"   ✗ No Matches    : {no_match}  ({no_match/total*100:.1f}%)")
        print("\n" + "-"*100)

        for i, r in enumerate(self.results, 1):
            print(f"\n{i:3}. {r['status']}  (Score: {r['match_score']:.2%})")
            print(f"      JSON  : {r['json_name']}")
            print(f"      PDF   : {r['pdf_name']}")
            print(f"      Voucher (JSON) : {r['voucher_json']}")
            print(f"      PDF Page       : {r['page']}")

        print("\n" + "="*100)

        mismatches = [r for r in self.results if r['status'] == '✗ NO MATCH']
        if mismatches:
            print(f"\n⚠️  {len(mismatches)} entries need review:")
            for r in mismatches:
                print(f"  • {r['json_name']}")
                print(f"    Best PDF match: {r['pdf_name']}  "
                      f"(Score: {r['match_score']:.2%})")
        else:
            print("\n✅  All entries matched successfully!")

    # ------------------------------------------------------------------ #
    #  Save text report — output path defaults to script directory
    # ------------------------------------------------------------------ #
    def save_report(self, output_path: str = None):
        if output_path is None:
            output_path = str(Path(__file__).parent / "contractor_validation_report.txt")

        # Make sure the directory exists
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)

        total    = len(self.results)
        exact    = sum(1 for r in self.results if '✓' in r['status'])
        fuzzy    = sum(1 for r in self.results if '~' in r['status'])
        no_match = sum(1 for r in self.results if '✗' in r['status'])

        with open(output_path, 'w', encoding='utf-8') as f:
            f.write("CONTRACTOR NAME VALIDATION REPORT\n")
            f.write("="*100 + "\n\n")
            if total:
                f.write(f"Total: {total}   "
                        f"Exact: {exact}   "
                        f"Fuzzy: {fuzzy}   "
                        f"No Match: {no_match}\n\n")
            for i, r in enumerate(self.results, 1):
                f.write(f"{i:3}. {r['status']}  (Score: {r['match_score']:.2%})\n")
                f.write(f"     JSON  : {r['json_name']}\n")
                f.write(f"     PDF   : {r['pdf_name']}\n")
                f.write(f"     Voucher (JSON) : {r['voucher_json']}\n")
                f.write(f"     PDF Page       : {r['page']}\n\n")

        print(f"\n💾 Report saved to: {output_path}")


# ------------------------------------------------------------------ #
#  Entry point
# ------------------------------------------------------------------ #
def main():
    # Paths — edit these to match your machine
    base      = Path(__file__).parent          # same folder as the script
    json_path = r"C:/Users/kruti/OneDrive/Desktop/Name_of_agency/data/Form_93_PWD_WEST_January_2026_data.json"
    pdf_path  = r"C:/Users/kruti/OneDrive/Desktop/Name_of_agency/data/Form_93.pdf"

    validator = ContractorValidator(json_path, pdf_path)
    results   = validator.validate(threshold=0.80)

    # Report saved next to the script; change the path if you prefer elsewhere
    validator.save_report()
    return results


if __name__ == "__main__":
    main()