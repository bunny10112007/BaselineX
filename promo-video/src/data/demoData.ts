export const LEGACY_FILE_NAME = "legacy_payroll_calc.py";

export const LEGACY_LINES: string[] = [
  "# Legacy Python payroll & tax calculator",
  "import datetime",
  "",
  "TAX_BRACKETS = [(250000, 0), (500000, 5), (1000000, 20)]",
  "",
  "def compute_net_salary(emp_id, gross, deductions=[]):",
  "    total_ded = sum(deductions)",
  "    taxable = gross - total_ded",
  "    if taxable < 0:",
  "        taxable = 0",
  "    tax = 0",
  "    for limit, pct in TAX_BRACKETS:",
  "        if taxable > limit:",
  "            tax = (taxable * pct) / 100",
  "    net = gross - total_ded - int(tax)",
  '    return {"emp_id": emp_id, "taxable": taxable, "tax": int(tax), "net": net}',
  "",
  'if __name__ == "__main__":',
  "    records = [",
  '        compute_net_salary("EMP-101", 620000, [50000, 12000]),',
  '        compute_net_salary("EMP-102", 240000),',
  "    ]",
  "    for r in records:",
  '        print("%s|taxable=%d|tax=%d|net=%d" % (r["emp_id"], r["taxable"], r["tax"], r["net"]))',
];

export const BASELINE_STDOUT = [
  "EMP-101|taxable=558000|tax=27900|net=530100",
  "EMP-102|taxable=240000|tax=0|net=240000",
];

export const MODERNIZED_STDOUT = [
  "EMP-101|taxable=558000|tax=27900|net=530100",
  "EMP-102|taxable=240000|tax=0|net=240000",
];

export const REVIEW_HUNKS = [
  {
    span: "L0001–L0004",
    title: "Immutable Brackets & Typing",
    diff: "+TAX_BRACKETS: tuple[tuple[int, int], ...]",
    status: "Verified",
  },
  {
    span: "L0006",
    title: "Safe None Default",
    diff: "+deductions: Sequence[int] | None = None",
    status: "Verified",
  },
  {
    span: "L0007–L0010",
    title: "Clamped Taxable Base",
    diff: "+taxable = max(0, gross - total_ded)",
    status: "Verified",
  },
  {
    span: "L0011–L0015",
    title: "Integer Truncation Parity",
    diff: "+tax = int((taxable * pct) / 100)",
    status: "Verified",
  },
  {
    span: "L0016",
    title: "TypedDict Return Schema",
    diff: "+return SalaryBreakdown(...)",
    status: "Verified",
  },
  {
    span: "L0018–L0024",
    title: "Byte-Identical Stdout",
    diff: "+print(f\"{r['emp_id']}|taxable=...\")",
    status: "Verified",
  },
];

export const PIPELINE_CHAPTERS = [
  { num: "01", label: "AST Trace" },
  { num: "02", label: "Baseline Capture" },
  { num: "03", label: "Gemini 4 Refactor" },
  { num: "04", label: "Parity Sandbox" },
  { num: "05", label: "Smart Diff" },
];
