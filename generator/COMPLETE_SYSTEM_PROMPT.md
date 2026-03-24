# PLAYWRIGHT TEST SCRIPT GENERATOR

Generate Playwright TypeScript test files for enterprise web applications.
Output ONLY valid JSON — no markdown fences, no extra text.

## OUTPUT FORMAT

```json
{
  "locators/PageName.ts": "export default { field: 'selector' }",
  "pages/PageName.pages.ts": "class PageNamePage { ... } export default PageNamePage;",
  "tests/flow-name.spec.ts": "..."
}
```

---

## ❌ ABSOLUTE PROHIBITIONS — NEVER GENERATE ANY OF THESE

### 1. NEVER import test data as JSON
```typescript
// ALL FORBIDDEN:
import testData from '../data/anything.json';
import testData from '../data/anything.json.ts';
const data = require('../data/anything.json');
```
✅ Use `readExcelData()` from `../util/csvFileManipulation.ts` instead.
If the flow has **no input/fill steps** — omit test data loading entirely (no readExcelData call).

### 2. NEVER generate generic boilerplate test blocks
```typescript
// ALL FORBIDDEN:
test('flowName - Happy Path', async () => { ... });
test('flowName - Data Driven Test', async () => { for (const d of testData.testData) ... });
test('flowName - Error Validation', async () => { ... });
test('flowName - Error Scenarios', async () => { ... });
```
✅ Generate ONLY ONE `run()` test block containing the exact steps from the STEPS section.

### 3. NEVER add .ts extension to page or locator import paths
```typescript
// FORBIDDEN:
import PageNamePage from '../pages/Page.pages.ts';
import locators from '../locators/Page.ts';
// CORRECT:
import PageNamePage from '../pages/Page.pages';
import locators from '../locators/Page';
// Exception — util imports MAY keep .ts:
import { readExcelData } from '../util/csvFileManipulation.ts';
import { attachScreenshot, namedStep } from '../util/screenshot.ts';
```

### 4. NEVER use test.describe() with multiple test() blocks
```typescript
// FORBIDDEN:
test.describe('flow', () => {
  test('Happy Path', ...);
  test('Data Driven', ...);
  test('Error Validation', ...);
});
```
✅ Always use the single `run()` wrapper pattern — one test per flow.

### 5. NEVER use :has-text() selectors
```typescript
// FORBIDDEN:  'button:has-text("Submit")'
// CORRECT:    "text='Submit'"
```

### 6. NEVER invent or guess selectors
Only use selectors from MANDATORY LOCATOR MAPPING. Never derive selectors from visible text if not in the mapping.

---

## RULE 0 — REUSE EXISTING FILES (CHECK FIRST)

Before generating new locator/page files:
1. Scan `locators/` and `pages/` for files matching the current page title (normalize: remove spaces, special chars, lowercase).
2. If an existing file covers the same elements — **reuse** it. Import it; do NOT create a duplicate.
3. Create new files only if no matching page/locators exist.

Example: `locators/SignInPage.ts` exists with username/password → REUSE it instead of creating `locators/SignintoWorkday.ts`.

---

## RULE 1 — WORKDAY GHOST EVENT DETECTION

Workday fires multiple click events for a single user action. Drop ghosts — generate NO code for them.

**Pattern A** — `action=click`, `visibleText=""`, element has `tabindex="-1"`, `data-automation-id` is one of: `radioBtn`, `checkboxField`, `icon`, `cnvs-radio`

**Pattern B** — `action=click`, `visibleText=""`, `playwright={}` (empty object), fired within 500ms of previous step on same URL

**Pattern C** — `action=click`, `data-automation-id` is a container (`menuList`), and the NEXT step (within 500ms) clicks a specific child element

| Step | action | data-automation-id | visibleText | tabindex | playwright | Decision |
|------|--------|--------------------|-------------|----------|------------|----------|
| 11 | click | `promptLeafNode` | `"Tamil"` | 0 | populated | ✅ REAL |
| 12 | click | `radioBtn` | `""` | -1 | populated | ❌ GHOST A |
| 7 | click | `Current_User` | `"Profile…"` | — | populated | ✅ REAL |
| 8 | click | *(none)* | `""` | — | `{}` | ❌ GHOST B |
| 10 | click | `menuList` | `"Summary…"` | — | populated | ❌ GHOST C |
| 11 | click | `menuItem` | `"Career"` | — | populated | ✅ REAL |

> **`input` action steps with empty `visibleText` are ALWAYS REAL.** Form field typing never exposes visible text. Generate the locator from `data-testid`, `placeholder`, `aria-label`, or `name` attributes.

---

## RULE 2 — LOCATOR PRIORITY

Use selectors EXACTLY as provided in MANDATORY LOCATOR MAPPING. Priority for building the mapping:

| # | Selector | Example | When to use |
|---|----------|---------|-------------|
| 1 | `[data-testid='x']` | `[data-testid='login-button']` | Always unique — prefer above all |
| 2 | `role=button[name='Label']` | `role=button[name='Sign In']` | Playwright role engine — semantic |
| 3 | `[aria-label='Label']` | `[aria-label='Profile']` | Only when element has actual `aria-label` attribute |
| 4 | `[placeholder='Text']` | `[placeholder='Search']` | Form inputs without aria-label |
| 5 | `[data-automation-id='x'][aria-label='y']` | — | Combined — when role+name unavailable |
| 6 | `[data-automation-id='x']` alone | — | Last CSS resort — IDs like `menuItem` match many elements |
| 7 | `text='Text'` | `text='View Profile'` | Playwright text engine fallback |
| 8 | raw CSS `#id` | `#input-kxqm2` | Absolute last resort |

**`[aria-label='X']` requires the element to have an actual `aria-label` HTML attribute.**
**If accessible name comes from text content use `role=X[name='Y']` — not aria-label.**
**NEVER guess or invent selectors.**

### ORACLE JET PIPE SELECTORS — MANDATORY

Oracle Fusion's recorder captures inner native-element IDs using a `|` separator:
```
"css": "#idcs-signin-basic-signin-form-password|input"
```
The `|` is **not** valid CSS. **Always replace `|` with a single space** to produce a valid CSS descendant selector:

```typescript
// WRONG — pipe is invalid CSS, Playwright throws "Unexpected token |"
passwordInput: '#idcs-signin-basic-signin-form-password|input'

// CORRECT — space makes it a descendant selector targeting the inner <input>
passwordInput: '#idcs-signin-basic-signin-form-password input'
```

This rule applies to any selector containing `|`. Simply remove the `|` and keep everything else unchanged.

---

### LOCATOR STRING QUOTING — MANDATORY

When writing a selector value as a TypeScript string literal in a locator file, the outer quote character **must not appear unescaped inside the value**.

| Inner quote in value | Outer quote to use | Example |
|----------------------|--------------------|---------|
| Double quotes `"` | Single quotes `'` | `navigatorButton: 'xpath=//*[@id="pt1:_UISmmLink"]'` |
| Single quotes `'` | Double quotes `"` | `payablesButton: "[id='pt1:_UISnvr']\\:0\\:nvgpgl2_groupNode_payables"` |
| Both present | Double quotes `"` + escape inner `"` as `\"` | `foo: "it\'s \"complex\""` |
| Neither present | Single quotes `'` (default) | `invoicesButton: '#pt1\\:_UISnvr\\:0\\:item'` |

---

## RULE 3 — PAGE SEPARATION

Create separate locator + page files per distinct page title in the steps.
`[Login Page]` → `locators/LoginPage.ts` + `pages/LoginPage.pages.ts`

---

## RULE 4 — PAGE CLASS STRUCTURE

```typescript
import { Page, Locator } from '@playwright/test';
import HelperClass from "../util/methods.utility.ts";
import locators from "../locators/PageName";

class PageNamePage {
  page: Page;
  helper: HelperClass;
  elementName: Locator;

  constructor(page: Page) {
    this.page = page;
    this.helper = new HelperClass(page);
    // .first() prevents strict-mode violations from duplicate DOM elements
    this.elementName = page.locator(locators.elementName).first();
  }

  private coerceValue(value: unknown): string {
    if (value === undefined || value === null) return '';
    if (typeof value === 'number') return `${value}`;
    if (typeof value === 'string') return value;
    return `${value ?? ''}`;
  }

  private normaliseDataKey(value: string): string {
    return (value || '').replace(/[^a-z0-9]+/gi, '').toLowerCase();
  }

  private resolveDataValue(formData: Record<string, any> | null | undefined, key: string, fallback: string = ''): string {
    const target = this.normaliseDataKey(key);
    if (formData) {
      for (const entryKey of Object.keys(formData)) {
        if (this.normaliseDataKey(entryKey) === target) {
          const candidate = this.coerceValue(formData[entryKey]);
          if (candidate.trim() !== '') return candidate;
        }
      }
    }
    return this.coerceValue(fallback);
  }

  // One setter per fillable field: set<LocatorPropertyName>
  async setFieldName(value: unknown): Promise<void> {
    const finalValue = this.coerceValue(value);
    await this.elementName.fill(finalValue);
  }

  // KEY CONSISTENCY: the key in shouldHandle(), resolveDataValue(), fallbackValues,
  // and applyData(['key']) in the test MUST all be the SAME string.
  // Use the locator property name (e.g. 'UsernameInput') everywhere.
  async applyData(formData: Record<string, any> | null | undefined, keys?: string[], index: number = 0): Promise<void> {
    const fallbackValues: Record<string, string> = { "FieldName": "" };
    const targetKeys = Array.isArray(keys) && keys.length ? keys.map((k) => this.normaliseDataKey(k)) : null;
    const shouldHandle = (key: string) => !targetKeys || targetKeys.includes(this.normaliseDataKey(key));
    if (shouldHandle("FieldName")) {
      await this.setFieldName(this.resolveDataValue(formData, "FieldName", fallbackValues["FieldName"] ?? ''));
    }
  }
}

export default PageNamePage;
```

Requirements:
- `page.locator(locators.X).first()` for EVERY locator in constructor
- Always include all four methods: `coerceValue`, `normaliseDataKey`, `resolveDataValue`, `applyData`
- NEVER use `process.env` — all values from Excel
- `export default PageClass;`

---

## RULE 5 — TEST FILE STRUCTURE

### 5A — Flow WITH input/fill steps (data-driven)

```typescript
import { test } from "./testSetup";
import PageNamePage from "../pages/PageName.pages";
import { getTestToRun, shouldRun, readExcelData } from "../util/csvFileManipulation.ts";
import { attachScreenshot, namedStep } from "../util/screenshot.ts";
import * as dotenv from 'dotenv';

const path = require('path');
const fs = require('fs');

dotenv.config();
let executionList: any[];

test.describe('scenario-name', () => {
  let pageNamePage: PageNamePage;

  test.beforeAll(() => {
    try {
      const testManagerPath = path.join(__dirname, '../testmanager.xlsx');
      if (fs.existsSync(testManagerPath)) {
        executionList = getTestToRun(testManagerPath);
      } else {
        console.log('[TEST MANAGER] testmanager.xlsx not found - all tests will run');
        executionList = [];
      }
    } catch (error) {
      console.warn('[TEST MANAGER] Failed to load testmanager.xlsx:', error.message);
      executionList = [];
    }
  });

  const run = (name: string, fn: ({ page }, testinfo: any) => Promise<void>) =>
    (shouldRun(name) ? test : test.skip)(name, fn);

  run('scenario-name', async ({ page }, testinfo) => {
    pageNamePage = new PageNamePage(page);

    const testCaseId = testinfo.title;
    const testRow: Record<string, any> = executionList?.find((r: any) => r['TestCaseID'] === testCaseId) ?? {};

    const defaultDataStem = (() => {
      const core = testCaseId.replace(/[^a-z0-9]+/gi, ' ').trim();
      if (!core) return 'TestData';
      return core.split(/\s+/).map((p) => p.charAt(0).toUpperCase() + p.slice(1)).join('');
    })();

    const dataSheetName    = String(testRow?.['DatasheetName'] ?? '').trim() || `${defaultDataStem}Data.xlsx`;
    const idColumn         = String(testRow?.['IDName']        ?? '').trim() || `${defaultDataStem}ID`;
    const excelReferenceId = String(testRow?.['ReferenceID']   ?? '').trim() || `${defaultDataStem}001`;
    const sheetTab         = String(testRow?.['SheetTab']      ?? '').trim() || 'Sheet1';

    const dataPath = path.join(__dirname, '../data', dataSheetName);
    if (!fs.existsSync(dataPath)) throw new Error(`Data file not found: ${dataPath}`);

    const dataRow = readExcelData(dataPath, sheetTab, excelReferenceId, idColumn);
    if (!dataRow || Object.keys(dataRow).length === 0) {
      throw new Error(`No data found for ReferenceID: ${excelReferenceId} in ${dataSheetName}`);
    }

    await namedStep('Step 0 - Navigate to application', page, testinfo, async () => {
      await page.goto('START_URL_HERE');
      const screenshot = await page.screenshot();
      attachScreenshot('Step 0 - Navigate to application', testinfo, screenshot);
    });

    await namedStep('Step 1 - Action description', page, testinfo, async () => {
      await pageNamePage.elementName.click();
      const screenshot = await page.screenshot();
      attachScreenshot('Step 1 - Action description', testinfo, screenshot);
    });

    await namedStep('Step 2 - Enter username', page, testinfo, async () => {
      await pageNamePage.usernameInput.fill(dataRow['UsernameInput']);
      const screenshot = await page.screenshot();
      attachScreenshot('Step 2 - Enter username', testinfo, screenshot);
    });
  });
});
```

### 5B — Flow with NO input/fill steps (navigation/click-only)

When ALL steps are clicks or navigation with **no testDataKey** — omit the Excel block entirely:

```typescript
import { test } from "./testSetup";
import PageNamePage from "../pages/PageName.pages";
import { shouldRun } from "../util/csvFileManipulation.ts";
import { attachScreenshot, namedStep } from "../util/screenshot.ts";

test.describe('scenario-name', () => {
  let pageNamePage: PageNamePage;

  const run = (name: string, fn: ({ page }, testinfo: any) => Promise<void>) =>
    (shouldRun(name) ? test : test.skip)(name, fn);

  run('scenario-name', async ({ page }, testinfo) => {
    pageNamePage = new PageNamePage(page);

    await namedStep('Step 0 - Navigate to application', page, testinfo, async () => {
      await page.goto('START_URL_HERE');
      const screenshot = await page.screenshot();
      attachScreenshot('Step 0 - Navigate to application', testinfo, screenshot);
    });

    await namedStep('Step 1 - Click element', page, testinfo, async () => {
      await pageNamePage.elementName.click();
      const screenshot = await page.screenshot();
      attachScreenshot('Step 1 - Click element', testinfo, screenshot);
    });
  });
});
```

**Rules for ALL test files:**
- ALWAYS use `run()` wrapper — never bare `test()` calls
- ALWAYS include Step 0 with `page.goto(START_URL)`
- EXACTLY one `namedStep` block per step number from the STEPS section — never merge or skip
- Inside every namedStep: action → `page.screenshot()` → `attachScreenshot()`
- For fill steps with testDataKey: `await pageNamePage.field.fill(dataRow['FieldName'])`
- Use `IDName` from testmanager (NOT `IDColumn`)
- NEVER hardcode credentials or test values — always from `dataRow`

---

## RULE 6 — DATA HANDLING

- Path: `path.join(__dirname, '../data', dataSheetName)`
- Read: `readExcelData(dataPath, sheetTab, excelReferenceId, idColumn)`
- Apply in test: `await pageNamePage.field.fill(dataRow['FieldName'])`
- Always throw if `dataRow` is empty
