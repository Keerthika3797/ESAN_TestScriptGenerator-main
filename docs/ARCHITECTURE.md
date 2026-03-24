# Oracle Fusion Test Automation Platform — Complete Architecture

> **Stack:** Python 3.11 · FastAPI · React (Vite) · Playwright · Chroma · vscode-copilot-bridge
> **Ports:** Frontend `3000` · Backend `8001` · Copilot Bridge `3030`
> **Last Updated:** 2026-03-15

---

## Table of Contents

1. [High-Level Architecture](#1-high-level-architecture)
2. [System Integration Map](#2-system-integration-map)
3. [Recorder](#3-recorder)
4. [Recorder → Step Review Integration](#4-recorder--step-review-integration)
5. [Step Review & SolidLocator Generation](#5-step-review--solidlocator-generation)
6. [Step Review → Git Clone Integration](#6-step-review--git-clone-integration)
7. [Git Cloning & Repo Discovery](#7-git-cloning--repo-discovery)
8. [Git Clone → Script Generation Integration](#8-git-clone--script-generation-integration)
9. [Test Script Generation & LLM Call](#9-test-script-generation--llm-call)
10. [Script Generation → Trial Run Integration](#10-script-generation--trial-run-integration)
11. [Trial Run & Auto Self-Healing](#11-trial-run--auto-self-healing)
12. [Self-Healing → Git Push Integration](#12-self-healing--git-push-integration)
13. [Push to Git](#13-push-to-git)
14. [Manual Test Case Generation (Parallel Path)](#14-manual-test-case-generation-parallel-path)
15. [Complete File Reference](#15-complete-file-reference)
16. [Key Facts Verified from Actual Code](#16-key-facts-verified-from-actual-code)

---

## 1. High-Level Architecture

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                     ORACLE FUSION TEST AUTOMATION PLATFORM                           │
├──────────────────────────────────────────────────────────────────────────────────────┤
│                                                                                      │
│  ┌────────────────────────────────────────────────────────────────────────────────┐  │
│  │                      REACT FRONTEND  (Vite, port 3000)                         │  │
│  │                                                                                │  │
│  │  ┌───────────┐  ┌───────────┐  ┌────────────┐  ┌───────────┐  ┌───────────┐  │  │
│  │  │ RECORDER  │  │   STEP    │  │   SCRIPT   │  │   TRIAL   │  │   TEST    │  │  │
│  │  │ CONTROL   │  │  REVIEW   │  │ GENERATION │  │ RUN VIEW  │  │   CASE    │  │  │
│  │  │           │  │           │  │  PREVIEW   │  │           │  │   GEN UI  │  │  │
│  │  └─────┬─────┘  └─────┬─────┘  └─────┬──────┘  └─────┬─────┘  └─────┬─────┘  │  │
│  └────────┼──────────────┼──────────────┼───────────────┼───────────────┼────────┘  │
│           │   HTTP REST  │              │               │               │            │
│           ▼              ▼              ▼               ▼               ▼            │
│  ┌────────────────────────────────────────────────────────────────────────────────┐  │
│  │                      FASTAPI BACKEND  (Uvicorn, port 8001)                     │  │
│  │                                                                                │  │
│  │   /api/recorder/*    /api/flows/*    /api/agentic/*    /api/test-cases/*        │  │
│  │                                                                                │  │
│  │  ┌──────────────┐  ┌─────────────┐  ┌──────────────┐  ┌────────────────────┐  │  │
│  │  │  RECORDER    │  │  LOCATOR    │  │   AGENTIC    │  │   TEST CASE        │  │  │
│  │  │  ENGINE      │  │  GENERATOR  │  │   SCRIPT     │  │   GENERATOR        │  │  │
│  │  │              │  │             │  │   AGENT      │  │                    │  │  │
│  │  │ Playwright   │  │ to_union_   │  │ gather_      │  │ query vector DB    │  │  │
│  │  │ headless     │  │ xpath()     │  │ context()    │  │ CopilotClient      │  │  │
│  │  │ browser      │  │ union XPath │  │ generate()   │  │ map_llm_to_        │  │  │
│  │  │              │  │ strategy    │  │ CopilotClient│  │ template()         │  │  │
│  │  └──────┬───────┘  └─────┬───────┘  └──────┬───────┘  └────────┬───────────┘  │  │
│  └─────────┼────────────────┼─────────────────┼───────────────────┼──────────────┘  │
│            │                │                 │                   │                  │
│    ┌───────┴──────┐  ┌──────┴──────┐  ┌───────┴──────┐  ┌────────┴──────────┐       │
│    │ generated_   │  │ .refined.   │  │  executor.py │  │  Chroma Vector DB │       │
│    │ flows/       │  │ json        │  │  self_healing│  │  vector_store/    │       │
│    │ *.refined.   │  │ assertConfig│  │  git_utils   │  │  artifact_type    │       │
│    │ json         │  │ per step    │  │  framework_  │  │  index            │       │
│    └──────────────┘  └─────────────┘  │  adapter     │  └───────────────────┘       │
│                                        └──────┬───────┘                              │
│                                               │                                      │
│                                    ┌──────────┴──────────┐                           │
│                                    │  vscode-copilot-    │                           │
│                                    │  bridge             │                           │
│                                    │  port 3030          │                           │
│                                    │  GitHub Copilot LLM │                           │
│                                    └─────────────────────┘                           │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 2. System Integration Map

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                            FULL SYSTEM DATA FLOW                                     │
│                                                                                      │
│  ┌─────────────────────────────┐                                                     │
│  │  Oracle Fusion App          │  ← tester navigates real app                        │
│  │  ecqg-test.fa.us2.oracle... │                                                     │
│  └──────────────┬──────────────┘                                                     │
│                 │ Playwright browser events                                           │
│                 ▼                                                                     │
│  ┌──────────────────────────────────────────┐                                        │
│  │  run_minimal_recorder.py                 │  STEP 1: RECORD                        │
│  │  • JS event listeners injected           │                                        │
│  │  • click / input / navigate captured    │                                        │
│  │  • sensitive fields masked               │                                        │
│  └──────────────┬───────────────────────────┘                                        │
│                 │                                                                     │
│                 ▼                                                                     │
│  ┌──────────────────────────────────────────┐                                        │
│  │  recorder_auto_ingest.py                 │  STEP 2: FINALIZE + INGEST             │
│  │  • dedup + step numbering                │                                        │
│  │  • default assertConfig per step         │                                        │
│  │  • writes .refined.json                  │                                        │
│  │  • ingests to Chroma (artifact_type=     │                                        │
│  │    test_case)                            │                                        │
│  └──────────────┬───────────────────────────┘                                        │
│                 │                                                                     │
│                 ▼                                                                     │
│  ┌──────────────────────────────────────────┐                                        │
│  │  generated_flows/<id>.refined.json       │  ◄── CENTRAL ARTIFACT                  │
│  │  {                                       │                                        │
│  │    flowId, startUrl, browser,            │                                        │
│  │    steps: [                              │                                        │
│  │      { step, action, pageUrl,            │                                        │
│  │        visibleText, element,             │                                        │
│  │        assertConfig: {                   │                                        │
│  │          locatorPreference,              │                                        │
│  │          xpath, testDataKey,             │                                        │
│  │          skipStep, isAssertion } }       │                                        │
│  │    ]                                     │                                        │
│  │  }                                       │                                        │
│  └──────┬──────────────────────┬────────────┘                                        │
│         │                      │                                                     │
│         ▼                      ▼                                                     │
│  ┌──────────────┐    ┌──────────────────────┐                                        │
│  │  STEP REVIEW │    │  SCRIPT GENERATION   │  STEP 4                               │
│  │  React UI    │    │  AgenticScriptAgent  │                                        │
│  │              │    │  gather_context()    │                                        │
│  │  per step:   │    │  • reads .refined.   │                                        │
│  │  assertConfig│    │    json ONLY         │                                        │
│  │  locator     │    │  • NO Chroma calls   │                                        │
│  │  preference  │    │  • filters skipStep  │                                        │
│  │  testDataKey │    │  • checks locator_   │                                        │
│  │  skipStep    │    │    cache.json        │                                        │
│  └──────┬───────┘    └──────────┬───────────┘                                        │
│         │  STEP 3               │                                                     │
│         │                       ▼                                                     │
│         │            ┌──────────────────────┐                                        │
│         │            │  CopilotClient       │  STEP 5: LLM CALL                      │
│         │            │  POST localhost:3030 │                                        │
│         │            │  → TypeScript files  │                                        │
│         │            │    locators/pages/   │                                        │
│         │            │    tests             │                                        │
│         │            └──────────┬───────────┘                                        │
│         │                       │                                                     │
│         │            ┌──────────┴───────────┐                                        │
│         │            │  executor.py         │  STEP 6: TRIAL RUN                     │
│         │            │  npx playwright test │                                        │
│         │            │  FAIL → auto heal    │                                        │
│         │            │  (no button press)   │                                        │
│         │            └──────────┬───────────┘                                        │
│         │                       │                                                     │
│         │  ┌────────────────────┴─────────────────────┐                              │
│         │  │  SELF-HEALING (if FAIL)                  │  STEP 6b                    │
│         │  │  mcp_integration.py  ← live DOM crawl    │                              │
│         │  │  CopilotClient       ← heal prompt       │                              │
│         │  │  locator_cache.json  ← persist healed    │                              │
│         │  │  retry run_trial()   ← max 3 attempts    │                              │
│         │  └────────────────────┬─────────────────────┘                              │
│         │                       │                                                     │
│         │            ┌──────────┴───────────┐                                        │
│         │            │  git_utils.py        │  STEP 7: PUSH                          │
│         │            │  git add/commit/push │                                        │
│         │            └──────────────────────┘                                        │
│         │                                                                             │
│         └──────────────────────────────────────────────────────────┐                 │
│                                                                     ▼                 │
│                                                      ┌─────────────────────────┐     │
│                                                      │  MANUAL TEST CASES      │     │
│                                                      │  test_case_generator.py │     │
│                                                      │  Chroma query_where()   │     │
│                                                      │  artifact_type=         │     │
│                                                      │  test_case/jira/        │     │
│                                                      │  ui_crawl               │     │
│                                                      │  → Excel output         │     │
│                                                      └─────────────────────────┘     │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 3. Recorder

### What it does
Records a real user session on Oracle Fusion by injecting JavaScript event listeners into the live browser, capturing every click/input/navigation with full element metadata, masking sensitive fields, and writing a structured refined JSON artifact.

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                RECORDER  —  app/recorder/run_minimal_recorder.py                     │
│                                                                                      │
│  ENTRY                                                                               │
│  python -m app.recorder.run_minimal_recorder                                         │
│  --url "https://ecqg-test.fa.us2.oraclecloud.com"                                    │
│  --session-name avr003                                                               │
│                                                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  PHASE 1: Browser Launch                                                     │    │
│  │                                                                              │    │
│  │  async_playwright()                                                          │    │
│  │  browser = await playwright.chromium.launch(headless=False)                  │    │
│  │  context = await browser.new_context()                                       │    │
│  │  page    = await context.new_page()                                          │    │
│  │  await page.goto(url)                                                        │    │
│  └────────────────────────────┬─────────────────────────────────────────────────┘    │
│                               │                                                      │
│                               ▼                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  PHASE 2: JS Event Listener Injection                                        │    │
│  │                                                                              │    │
│  │  page.on('load',            inject_listeners)                                │    │
│  │  page.on('framenavigated',  inject_listeners)                                │    │
│  │                                                                              │    │
│  │  inject_listeners() → page.evaluate():                                       │    │
│  │    document.addEventListener('click',   captureClick,   {capture:true})      │    │
│  │    document.addEventListener('change',  captureChange,  {capture:true})      │    │
│  │    document.addEventListener('input',   captureInput,   {capture:true})      │    │
│  │    document.addEventListener('keydown', captureKeydown, {capture:true})      │    │
│  └────────────────────────────┬─────────────────────────────────────────────────┘    │
│                               │                                                      │
│                               ▼                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  PHASE 3: Per-Event Data Captured (JS inside page context)                   │    │
│  │                                                                              │    │
│  │  Each event produces:                                                        │    │
│  │  {                                                                           │    │
│  │    action:      "click" | "input" | "navigate" | "keydown",                  │    │
│  │    timestamp:   Date.now(),                                                  │    │
│  │    pageUrl:     window.location.href,                                        │    │
│  │    pageTitle:   document.title,                                              │    │
│  │    visibleText: element.innerText || element.value,                          │    │
│  │    pageId:      "page-1",    ← increments per navigation                    │    │
│  │                                                                              │    │
│  │    element: {                                                                │    │
│  │      tag:         el.tagName.toLowerCase(),                                  │    │
│  │      id:          el.id,                                                     │    │
│  │      name:        el.name,                                                   │    │
│  │      type:        el.type,                                                   │    │
│  │      class:       el.className,                                              │    │
│  │      title:       el.title,                                                  │    │
│  │      aria_label:  el.getAttribute('aria-label'),                             │    │
│  │      placeholder: el.getAttribute('placeholder'),                            │    │
│  │      role:        el.getAttribute('role'),                                   │    │
│  │      href:        el.href,                                                   │    │
│  │      value:       isSensitive ? "[MASKED]" : el.value,                       │    │
│  │      valueMasked: isSensitive,                                               │    │
│  │                                                                              │    │
│  │      selector: {                                                             │    │
│  │        css:   "#idcs-signin-basic-signin-form-username|input",               │    │
│  │        xpath: "//input[@id='idcs-signin-basic-signin-form-username|input']", │    │
│  │        playwright: {                                                         │    │
│  │          byRole:  "page.getByRole('textbox',{name:'User Name'})",            │    │
│  │          byLabel: "page.getByLabel('User Name')",                            │    │
│  │          byText:  "page.getByText('User Name')"                              │    │
│  │        }                                                                     │    │
│  │      }                                                                       │    │
│  │    }                                                                         │    │
│  │  }                                                                           │    │
│  └────────────────────────────┬─────────────────────────────────────────────────┘    │
│                               │                                                      │
│                               ▼                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  PHASE 4: Sensitive Field Masking                                            │    │
│  │  app/recorder/metadata_utils.py::sanitize_events()                           │    │
│  │                                                                              │    │
│  │  sensitive_fields = ['password','secret','token','otp','pin','pass']         │    │
│  │                                                                              │    │
│  │  if el.type == 'password'                                                    │    │
│  │  OR el.name.lower() in sensitive_fields:                                     │    │
│  │      event.element.value       = "[MASKED]"                                  │    │
│  │      event.element.valueMasked = True                                        │    │
│  │      metadata.sensitive_fields_masked = True                                 │    │
│  └────────────────────────────┬─────────────────────────────────────────────────┘    │
│                               │                                                      │
│                               ▼                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  PHASE 5: Finalization (on Ctrl+C / session end)                             │    │
│  │  app/recorder/recorder_auto_ingest.py::finalize()                            │    │
│  │                                                                              │    │
│  │  • remove consecutive duplicate events                                       │    │
│  │  • assign sequential step: 1, 2, 3, ...                                      │    │
│  │  • add default assertConfig to every step:                                   │    │
│  │    {                                                                         │    │
│  │      locatorPreference: "solidLocator",                                      │    │
│  │      xpath:             "",                ← filled by locator_generator     │    │
│  │      testDataKey:       null,                                                │    │
│  │      skipStep:          false,                                               │    │
│  │      isAssertion:       false,                                               │    │
│  │      matchType:         "containsText"                                       │    │
│  │    }                                                                         │    │
│  │  • write generated_flows/<id>-<id>.refined.json                              │    │
│  │  • ingest to Chroma (artifact_type="test_case")                              │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│                                                                                      │
│  OUTPUT: generated_flows/avr003-avr003.refined.json                                  │
│  {                                                                                   │
│    metadataVersion: "2025.minimal",                                                  │
│    flowId:          "avr003",                                                        │
│    flow_name:       "avr003",                                                        │
│    refinedVersion:  "2025.10",                                                       │
│    startUrl:        "https://ecqg-test.fa.us2.oraclecloud.com",                      │
│    browser:         "chromium",                                                      │
│    startTime:       "2026-03-15T10:42:32.270458",                                    │
│    pages:           { "page-1": { pageId, url, title, openedAt } },                  │
│    steps: [                                                                          │
│      { step:1,  action:"input",  pageUrl:"...signin",                                │
│        assertConfig:{ locatorPreference:"solidLocator", xpath:"",                    │
│                       testDataKey:null, skipStep:false,                              │
│                       isAssertion:false } },                                         │
│      ...18 steps total (6 OTP steps will be skipStep=true after review)              │
│    ]                                                                                 │
│  }                                                                                   │
│                                                                                      │
│  FILES:                                                                              │
│  app/recorder/run_minimal_recorder.py    ← entry point, browser + JS injection      │
│  app/recorder/recorder_auto_ingest.py    ← finalize, write JSON, ingest Chroma      │
│  app/recorder/metadata_utils.py          ← sanitize_events(), field masking         │
│  generated_flows/<id>-<id>.refined.json  ← output artifact                          │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 4. Recorder → Step Review Integration

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                       RECORDER → STEP REVIEW HANDOFF                                 │
│                                                                                      │
│  generated_flows/avr003-avr003.refined.json   written to disk by recorder            │
│         │                                                                            │
│         ▼                                                                            │
│  GET /api/flows/avr003                                                               │
│  app/api/routers/flows.py                                                            │
│  reads refined.json → returns steps[] array to React                                │
│         │                                                                            │
│         ▼                                                                            │
│  React Step Review Screen renders per step:                                          │
│  • step number, action type, pageUrl, visibleText                                    │
│  • raw recorded selectors (css / xpath / byRole / byLabel)                           │
│  • assertConfig fields — all editable by user                                        │
│         │                                                                            │
│         │  ← user edits assertConfig fields                                          │
│         │                                                                            │
│         ▼                                                                            │
│  POST /api/flows/avr003/update-step                                                  │
│  Body: { stepNum: 10, assertConfig: { locatorPreference:"solidLocator",              │
│          xpath:"//a[@id='pt1:_UISmmLink'] | //a[@title='Navigator']",               │
│          skipStep:false, testDataKey:null, isAssertion:false } }                     │
│         │                                                                            │
│         ▼                                                                            │
│  Backend writes updated assertConfig into refined.json on disk                       │
│                                                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  KEY POINT:                                                                  │    │
│  │  assertConfig is PERSISTED to .refined.json after every user edit           │    │
│  │  AgenticScriptAgent reads ONLY this file — not Chroma — for generation      │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 5. Step Review & SolidLocator Generation

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│            STEP REVIEW  —  React UI + app/locator_generator.py                       │
│                                                                                      │
│  REACT STEP REVIEW PANEL (per step)                                                  │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  Step 10 │ click │ https://ecqg-test.fa.us2.oraclecloud.com/fscmUI/...       │    │
│  │  visibleText: "Navigator"                                                    │    │
│  │                                                                              │    │
│  │  Locator Strategy: [solidLocator ▼]                                         │    │
│  │                    [byRole        ]  ← uses element.selector.playwright      │    │
│  │                    [css           ]  ← uses element.selector.css             │    │
│  │                                                                              │    │
│  │  Generated SolidLocator XPath (read-only display):                          │    │
│  │  xpath=//a[@id='pt1:_UISmmLink'] |                                          │    │
│  │         //a[@title='Navigator'] |                                           │    │
│  │         //a[@role='link' and normalize-space(.)='Navigator'] |              │    │
│  │         //a[normalize-space(.)='Navigator']                                 │    │
│  │                                                                              │    │
│  │  Test Data Key:  [username]  ← env var name for input fields                │    │
│  │  Skip Step:      [ ]         ← tick for OTP / MFA steps                     │    │
│  │  Is Assertion:   [ ]         ← tick to add expect() in spec                 │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│                                                                                      │
│  SOLIDLOCATOR GENERATION                                                             │
│  POST /api/flows/avr003/generate-locator                                             │
│  Body: { element: { id, title, aria_label, role, text, tag, name, class } }          │
│         │                                                                            │
│         ▼                                                                            │
│  app/locator_generator.py::to_union_xpath(element)                                   │
│                                                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  UNION XPATH CONSTRUCTION — Tier Priority                                    │    │
│  │                                                                              │    │
│  │  candidates = []                                                             │    │
│  │                                                                              │    │
│  │  TIER 1 — ID attribute (most stable in Oracle ADF)                           │    │
│  │  if element.id:                                                              │    │
│  │    candidates.append(f"//{tag}[@id='{id}']")                                 │    │
│  │    → "//a[@id='pt1:_UISmmLink']"                                             │    │
│  │                                                                              │    │
│  │  TIER 2 — ARIA label                                                         │    │
│  │  if element.aria_label:                                                      │    │
│  │    candidates.append(f"//{tag}[@aria-label='{aria_label}']")                 │    │
│  │    → "//a[@aria-label='Navigator']"                                          │    │
│  │                                                                              │    │
│  │  TIER 3 — Title attribute                                                    │    │
│  │  if element.title:                                                           │    │
│  │    candidates.append(f"//{tag}[@title='{title}']")                           │    │
│  │    → "//a[@title='Navigator']"                                               │    │
│  │                                                                              │    │
│  │  TIER 4 — Role + normalized text                                             │    │
│  │  if element.role and element.text:                                           │    │
│  │    candidates.append(                                                        │    │
│  │      f"//{tag}[@role='{role}' and normalize-space(.)='{text}']")             │    │
│  │    → "//a[@role='link' and normalize-space(.)='Navigator']"                  │    │
│  │                                                                              │    │
│  │  TIER 5 — Visible text only                                                  │    │
│  │  if element.text:                                                            │    │
│  │    candidates.append(f"//{tag}[normalize-space(.)='{text}']")                │    │
│  │    → "//a[normalize-space(.)='Navigator']"                                   │    │
│  │                                                                              │    │
│  │  TIER 6 — Name attribute                                                     │    │
│  │  if element.name:                                                            │    │
│  │    candidates.append(f"//{tag}[@name='{name}']")                             │    │
│  │                                                                              │    │
│  │  RESULT = "xpath=" + " | ".join(candidates[:4])   ← max 4 clauses           │    │
│  │                                                                              │    │
│  │  WHY UNION?                                                                  │    │
│  │  Playwright evaluates left → right, uses first match                         │    │
│  │  If Oracle ADF re-renders DOM and loses id, title clause still matches       │    │
│  │  If title also gone, role+text or text-only clause survives                  │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│         │                                                                            │
│         ▼                                                                            │
│  assertConfig written back to .refined.json:                                         │
│  {                                                                                   │
│    locatorPreference: "solidLocator",                                                │
│    xpath: "//a[@id='pt1:_UISmmLink'] | //a[@title='Navigator'] |                    │
│            //a[@role='link' and normalize-space(.)='Navigator'] |                   │
│            //a[normalize-space(.)='Navigator']",                                    │
│    testDataKey: null,                                                                │
│    skipStep:    false,                                                               │
│    isAssertion: false                                                                │
│  }                                                                                   │
│                                                                                      │
│  SPECIAL CASES IN avr003:                                                            │
│  step 1  (username input):  testDataKey="username",  skipStep=false                  │
│  step 2  (password input):  testDataKey="password",  skipStep=false                  │
│  step 4-9 (OTP digits):     skipStep=true  → excluded from all generation           │
│  step 13 (Schedule New):    locatorPreference="byRole"                               │
│                             → page.getByRole('button',{name:'Schedule New Process'}) │
│                                                                                      │
│  FILES:                                                                              │
│  app/locator_generator.py           ← to_union_xpath() method                       │
│  app/api/routers/flows.py           ← /generate-locator, /update-step endpoints     │
│  generated_flows/<id>.refined.json  ← assertConfig written here after each edit     │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 6. Step Review → Git Clone Integration

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                     STEP REVIEW → GIT CLONE HANDOFF                                  │
│                                                                                      │
│  All steps reviewed ✓                                                                │
│  assertConfig saved to .refined.json for every step                                  │
│         │                                                                            │
│         ▼                                                                            │
│  User moves to Script Generation screen in React UI                                  │
│  Provides:                                                                           │
│    Repo URL:  https://github.com/org/playwright-fw.git                               │
│    Branch:    main                                                                   │
│    Session:   avr003                                                                 │
│         │                                                                            │
│  POST /api/agentic/clone                                                             │
│  { repoUrl, branch, targetDir }                                                      │
│         │                                                                            │
│         ▼                                                                            │
│  git_utils.clone_repo()  +  framework_adapter.FrameworkProfile.discover()            │
│         │                                                                            │
│         ▼                                                                            │
│  FrameworkProfile ready:                                                             │
│  { pages_dir, locators_dir, tests_dir, base_url, framework }                         │
│  → used ONLY for file path mapping after LLM generation                              │
│  → NOT sent inside the LLM prompt                                                    │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 7. Git Cloning & Repo Discovery

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                  GIT CLONING  —  app/git_utils.py + app/framework_adapter.py         │
│                                                                                      │
│  POST /api/agentic/clone                                                             │
│  Body: { repoUrl, branch, targetDir }                                                │
│         │                                                                            │
│         ▼                                                                            │
│  git_utils.clone_repo(repo_url, target_dir, branch)                                  │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  if target_dir already exists:                                               │    │
│  │    pull_latest(target_dir, branch)                                           │    │
│  │    subprocess: ["git", "-C", target_dir, "pull", "origin", branch]           │    │
│  │                                                                              │    │
│  │  else (first time):                                                          │    │
│  │    embed PAT in URL:                                                         │    │
│  │    auth_url = "https://<PAT>@github.com/org/playwright-fw.git"              │    │
│  │    subprocess.run(["git", "clone", auth_url, target_dir],                   │    │
│  │                   capture_output=True, text=True)                            │    │
│  │                                                                              │    │
│  │    if branch != default:                                                     │    │
│  │      subprocess.run(["git", "-C", target_dir, "checkout", branch])           │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│         │                                                                            │
│         ▼                                                                            │
│  framework_adapter.FrameworkProfile.discover(target_dir)                             │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  Scans cloned repo directory tree:                                           │    │
│  │                                                                              │    │
│  │  pages/     OR  src/pages/       → pages_dir                                 │    │
│  │  locators/  OR  src/locators/    → locators_dir                              │    │
│  │  tests/     OR  e2e/             → tests_dir                                 │    │
│  │                                                                              │    │
│  │  playwright.config.ts            → reads baseURL value                       │    │
│  │  package.json                    → reads @playwright/test version            │    │
│  │                                                                              │    │
│  │  Returns:                                                                    │    │
│  │  {                                                                           │    │
│  │    pages_dir:    "src/pages/",                                               │    │
│  │    locators_dir: "src/locators/",                                            │    │
│  │    tests_dir:    "tests/",                                                   │    │
│  │    base_url:     "https://ecqg-test.fa.us2.oraclecloud.com",                 │    │
│  │    framework:    "playwright-ts"                                             │    │
│  │  }                                                                           │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│         │                                                                            │
│         ▼                                                                            │
│  GET /api/agentic/repo-info                                                          │
│  git_utils.get_repo_info(target_dir)                                                 │
│  Returns: { remote_url, current_branch, last_commit, framework_profile }             │
│                                                                                      │
│  FILES:                                                                              │
│  app/git_utils.py            ← clone_repo(), pull_latest(), push_to_git()           │
│  app/framework_adapter.py    ← FrameworkProfile.discover(), _map_files_to_repo()    │
│  app/api/routers/agentic.py  ← /clone, /repo-info endpoints                        │
│  cloned_repos/<repo-name>/   ← local clone on server filesystem                    │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 8. Git Clone → Script Generation Integration

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                  GIT CLONE → SCRIPT GENERATION HANDOFF                               │
│                                                                                      │
│  FrameworkProfile:                                                                   │
│  { pages_dir, locators_dir, tests_dir, base_url }                                    │
│         │                                                                            │
│         │  + generated_flows/avr003-avr003.refined.json (assertConfig per step)      │
│         │  + app/locator_cache.json (healed locator overrides, if any exist)         │
│         │                                                                            │
│         ▼                                                                            │
│  POST /api/agentic/preview    (user sees Markdown summary first)                     │
│  POST /api/agentic/generate   (user confirms → TypeScript files generated)           │
│         │                                                                            │
│         ▼                                                                            │
│  AgenticScriptAgent.gather_context()                                                 │
│  • reads .refined.json from filesystem (NO Chroma query here)                        │
│  • filters out steps where assertConfig.skipStep == true                             │
│  • resolves locator per step from assertConfig                                       │
│  • applies locator_cache.json overrides (healed selectors from prior runs)           │
│  • assembles flat steps array → LLM prompt                                           │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 9. Test Script Generation & LLM Call

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│   SCRIPT GENERATION  —  app/generators/agentic_script_agent.py                       │
│   LLM CALL           —  app/core/llm_client_copilot.py                               │
│                                                                                      │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│  STAGE A: CONTEXT ASSEMBLY — gather_context()                                        │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│                                                                                      │
│  SOURCE: generated_flows/avr003-avr003.refined.json  (filesystem, NOT Chroma)        │
│                                                                                      │
│  1. Read all steps from .refined.json                                                │
│  2. Filter: remove steps where assertConfig.skipStep == true                         │
│     avr003: EXCLUDED steps 4,5,6,7,8,9  (OTP/MFA)                                   │
│     INCLUDED: 1,2,3,10,11,12,13,14,15,16,17,18 (12 active steps)                    │
│                                                                                      │
│  3. Resolve locator per step:                                                        │
│     ┌──────────────────────────────────────────────────────────────────────────┐    │
│     │  if assertConfig.locatorPreference == "solidLocator":                    │    │
│     │    locator = assertConfig.xpath   (union xpath from locator_generator)   │    │
│     │    → "xpath=//a[@id='pt1:_UISmmLink'] | //a[@title='Navigator']"         │    │
│     │                                                                          │    │
│     │  if assertConfig.locatorPreference == "byRole":                          │    │
│     │    locator = element.selector.playwright.byRole  (from recorded data)    │    │
│     │    → "page.getByRole('button',{name:'Schedule New Process'})"            │    │
│     │                                                                          │    │
│     │  if assertConfig.locatorPreference == "css":                             │    │
│     │    locator = element.selector.css                                        │    │
│     └──────────────────────────────────────────────────────────────────────────┘    │
│                                                                                      │
│  4. Check locator_cache.json for overrides:                                          │
│     { "avr003": { "10": "xpath=//*[@id='pt1:_UISmmLink']" } }                       │
│     → step 10 locator replaced with previously healed version                       │
│                                                                                      │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│  STAGE B: LLM PROMPT CONSTRUCTION                                                    │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│                                                                                      │
│  app/core/llm_client_copilot.py::CopilotClient.chat(messages)                        │
│  POST http://localhost:3030/v1/chat/completions                                       │
│  (vscode-copilot-bridge proxies to GitHub Copilot — NO Azure)                        │
│                                                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  SYSTEM MESSAGE:                                                             │    │
│  │  "You are a Playwright TypeScript expert for Oracle Fusion enterprise apps.  │    │
│  │   Generate TypeScript test assets as JSON with keys:                        │    │
│  │   locators, pages, tests.                                                    │    │
│  │   Use EXACTLY the locators provided — do not invent new selectors.          │    │
│  │   Wrap testDataKey fields as process.env.<KEY> || ''.                       │    │
│  │   Add expect() calls only for steps where isAssertion=true."                │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│                                                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  USER MESSAGE (avr003 example):                                              │    │
│  │                                                                              │    │
│  │  "Scenario: Oracle Fusion Scheduled Processes - Create Mass Additions        │    │
│  │                                                                              │    │
│  │   Steps:                                                                    │    │
│  │   [                                                                          │    │
│  │     { step:1,  action:'input',                                               │    │
│  │       pageUrl:'...signin', visibleText:'username',                           │    │
│  │       locator:'xpath=//input[@id=\'idcs-...-username|input\']',              │    │
│  │       testDataKey:'username', isAssertion:false },                           │    │
│  │                                                                              │    │
│  │     { step:2,  action:'input',                                               │    │
│  │       locator:'xpath=//input[@id=\'idcs-...-password|input\']',              │    │
│  │       testDataKey:'password', isAssertion:false },                           │    │
│  │                                                                              │    │
│  │     { step:3,  action:'click', visibleText:'Sign In',                        │    │
│  │       locator:'xpath=//button[@id=\'idcs-...-submit\']', testDataKey:null }, │    │
│  │                                                                              │    │
│  │     { step:10, action:'click', visibleText:'Navigator',                      │    │
│  │       locator:'xpath=//a[@id=\'pt1:_UISmmLink\'] |                          │    │
│  │               //a[@title=\'Navigator\']',                                   │    │
│  │       testDataKey:null, isAssertion:false },                                 │    │
│  │                                                                              │    │
│  │     { step:11, action:'click', visibleText:'Tools',                          │    │
│  │       locator:'xpath=//div[@title=\'Tools\']', testDataKey:null },           │    │
│  │                                                                              │    │
│  │     { step:12, action:'click', visibleText:'Scheduled Processes',            │    │
│  │       locator:'xpath=//a[@title=\'Scheduled Processes\']',                  │    │
│  │       testDataKey:null },                                                    │    │
│  │                                                                              │    │
│  │     { step:13, action:'click', visibleText:'Schedule New Process',           │    │
│  │       locator:'page.getByRole(\'button\',{name:\'Schedule New Process\'})',  │    │
│  │       testDataKey:null },                                                    │    │
│  │                                                                              │    │
│  │     { step:14, action:'click', visibleText:'Search',                         │    │
│  │       locator:'xpath=//*[@id=\'...:selectOneChoice2::lovIconId\']' },        │    │
│  │                                                                              │    │
│  │     { step:15, action:'click', visibleText:'Create Mass Additions',          │    │
│  │       locator:'xpath=//span[normalize-space(.)=\'Create Mass Additions\']' },│    │
│  │                                                                              │    │
│  │     { step:16, action:'click', visibleText:'OK',                             │    │
│  │       locator:'xpath=//*[@id=\'...:snpokbtnid\']' },                         │    │
│  │                                                                              │    │
│  │     { step:17, action:'click', visibleText:'Cancel',                         │    │
│  │       locator:'xpath=//a[normalize-space(.)=\'Cancel\']' }                   │    │
│  │   ]"                                                                         │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│                                                                                      │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│  STAGE C: LLM RESPONSE → TypeScript JSON                                             │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│                                                                                      │
│  LLM returns JSON:                                                                   │
│  {                                                                                   │
│    "locators": {                                                                     │
│      "ScheduledProcessesLocators.ts":                                                │
│        "export const ScheduledProcessesLocators = {\n"                               │
│        "  usernameInput: (page) => page.locator(\n"                                  │
│        "    \"xpath=//input[@id='idcs-...-username|input']\"),\n"                    │
│        "  passwordInput: (page) => page.locator(\n"                                  │
│        "    \"xpath=//input[@id='idcs-...-password|input']\"),\n"                    │
│        "  navigator:     (page) => page.locator(\n"                                  │
│        "    \"xpath=//a[@id='pt1:_UISmmLink'] | //a[@title='Navigator']\"),\n"       │
│        "  toolsMenu:     (page) => page.locator(\"xpath=//div[@title='Tools']\"),\n" │
│        "  schedNewProc:  (page) => page.getByRole('button',\n"                       │
│        "    { name: 'Schedule New Process' }),\n"                                    │
│        "  okButton:      (page) => page.locator(\"xpath=//*[@id='...:snpokbtnid']\")"│
│        "};\n"                                                                        │
│    },                                                                                │
│    "pages": {                                                                        │
│      "ScheduledProcessesPage.ts":                                                    │
│        "export class ScheduledProcessesPage {\n"                                     │
│        "  constructor(private page: Page) {}\n"                                      │
│        "  async login(username: string, password: string) {\n"                       │
│        "    await ScheduledProcessesLocators.usernameInput(this.page).fill(username);\n"│
│        "    await ScheduledProcessesLocators.passwordInput(this.page).fill(password);\n"│
│        "    await this.page.locator(\"xpath=//button[@id='...-submit']\").click();\n"│
│        "  }\n"                                                                       │
│        "  async navigateToScheduledProcesses() {\n"                                  │
│        "    await ScheduledProcessesLocators.navigator(this.page).click();\n"        │
│        "    await ScheduledProcessesLocators.toolsMenu(this.page).click();\n"        │
│        "    await this.page.locator(\"xpath=//a[@title='Scheduled Processes']\").click();\n"│
│        "  }\n"                                                                       │
│        "  async createMassAdditions() {\n"                                           │
│        "    await ScheduledProcessesLocators.schedNewProc(this.page).click();\n"     │
│        "    await this.page.locator(\"xpath=//*[@id='...:lovIconId']\").click();\n"  │
│        "    await this.page.locator(\"xpath=//span[normalize-space(.)='Create Mass Additions']\").click();\n"│
│        "    await ScheduledProcessesLocators.okButton(this.page).click();\n"         │
│        "  }\n"                                                                       │
│        "}\n"                                                                         │
│    },                                                                                │
│    "tests": {                                                                        │
│      "scheduledProcesses.spec.ts":                                                   │
│        "import { test, expect } from '@playwright/test';\n"                          │
│        "import { ScheduledProcessesPage } from '../pages/ScheduledProcessesPage';\n" │
│        "\n"                                                                          │
│        "const testData = {\n"                                                        │
│        "  username: process.env.USERNAME || '',\n"                                   │
│        "  password: process.env.PASSWORD || ''\n"                                   │
│        "};\n"                                                                        │
│        "\n"                                                                          │
│        "test('avr003 - Create Mass Additions via Scheduled Processes',\n"             │
│        "  async ({ page }) => {\n"                                                   │
│        "    const sp = new ScheduledProcessesPage(page);\n"                          │
│        "    await sp.login(testData.username, testData.password);\n"                 │
│        "    await sp.navigateToScheduledProcesses();\n"                              │
│        "    await sp.createMassAdditions();\n"                                       │
│        "    await page.locator(\"xpath=//a[normalize-space(.)='Cancel']\").click();\n"│
│        "  });\n"                                                                     │
│    }                                                                                 │
│  }                                                                                   │
│                                                                                      │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│  STAGE D: FILE PATH MAPPING → Cloned Repo                                            │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│                                                                                      │
│  framework_adapter.FrameworkProfile._map_files_to_repo(llm_json, repo_dir)           │
│                                                                                      │
│  "locators/ScheduledProcessesLocators.ts"                                            │
│    → cloned_repos/my-repo/src/locators/ScheduledProcessesLocators.ts                 │
│  "pages/ScheduledProcessesPage.ts"                                                   │
│    → cloned_repos/my-repo/src/pages/ScheduledProcessesPage.ts                        │
│  "tests/scheduledProcesses.spec.ts"                                                  │
│    → cloned_repos/my-repo/tests/scheduledProcesses.spec.ts                           │
│                                                                                      │
│  WHAT LLM DOES:                                                                      │
│  ✅ wraps provided locators into TypeScript class structure                           │
│  ✅ creates Page Object pattern with method groupings                                 │
│  ✅ generates test spec with testData from testDataKey                               │
│  ✅ adds expect() assertions for isAssertion=true steps                              │
│  ✅ produces clean imports between locators/pages/tests                              │
│                                                                                      │
│  WHAT LLM DOES NOT DO:                                                               │
│  ❌ choose selector strategy (done in Step Review)                                    │
│  ❌ generate new xpaths (uses exact locators from assertConfig.xpath)                 │
│  ❌ query Chroma / vector_db                                                         │
│  ❌ read the cloned repo scaffold                                                    │
│                                                                                      │
│  FILES:                                                                              │
│  app/generators/agentic_script_agent.py  ← gather_context, generate_preview, generate│
│  app/core/llm_client_copilot.py          ← CopilotClient.chat()                     │
│  app/framework_adapter.py                ← FrameworkProfile, _map_files_to_repo     │
│  app/api/routers/agentic.py              ← /preview, /generate endpoints            │
│  app/locator_cache.json                  ← healed locator overrides (optional)      │
│  generated_flows/<id>.refined.json       ← ONLY input, NO Chroma in this path       │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 10. Script Generation → Trial Run Integration

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                   SCRIPT GENERATION → TRIAL RUN HANDOFF                              │
│                                                                                      │
│  LLM output JSON mapped to real repo file paths                                      │
│  TypeScript files displayed in React UI for user review                              │
│         │                                                                            │
│         │  User clicks "Run Trial"                                                   │
│         │                                                                            │
│  POST /api/agentic/trial                                                             │
│  {                                                                                   │
│    spec_content: "<full .spec.ts file content as string>",                           │
│    base_url:     "https://ecqg-test.fa.us2.oraclecloud.com",                         │
│    browser:      "chromium",                                                         │
│    session_id:   "avr003"                                                            │
│  }                                                                                   │
│         │                                                                            │
│         ▼                                                                            │
│  executor.run_trial()                                                                │
│  → If PASS ✅: return result immediately                                              │
│  → If FAIL ❌: self_healing_with_mcp.heal() called AUTOMATICALLY                     │
│               NO user button press, NO separate API call                             │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 11. Trial Run & Auto Self-Healing

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│   TRIAL RUN     —  app/executor.py                                                   │
│   SELF-HEALING  —  app/self_healing_with_mcp.py + app/recorder/mcp_integration.py   │
│                                                                                      │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│  TRIAL RUN  (executor.py::run_trial)                                                 │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│                                                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  1. Write temp spec to filesystem                                            │    │
│  │     path    = /tmp/<uuid>.spec.ts                                            │    │
│  │     content = spec_content from request body                                 │    │
│  │                                                                              │    │
│  │  2. Run via subprocess                                                       │    │
│  │     cmd = ["npx", "playwright", "test",                                      │    │
│  │            "/tmp/<uuid>.spec.ts",                                            │    │
│  │            "--reporter=json",                                                │    │
│  │            "--browser=chromium"]                                             │    │
│  │     result = subprocess.run(cmd,                                             │    │
│  │              capture_output=True, text=True, timeout=120)                   │    │
│  │                                                                              │    │
│  │  3. Evaluate result                                                          │    │
│  │     returncode == 0  →  PASS ✅  →  return { success:True }                  │    │
│  │     returncode != 0  →  FAIL ❌  →  auto-call self_heal()                    │    │
│  │                                      (internally, same request thread)       │    │
│  │                                      NO BUTTON, NO USER ACTION              │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│                                                                                      │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│  AUTO SELF-HEALING  (self_healing_with_mcp.py::heal)                                 │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│                                                                                      │
│  for attempt in range(1, 4):    ← max 3 auto-attempts                               │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │                                                                              │    │
│  │  ── ATTEMPT N of 3 ────────────────────────────────────────────────────────  │    │
│  │                                                                              │    │
│  │  STEP 1: Live Page DOM Capture                                               │    │
│  │  app/recorder/mcp_integration.py::PlaywrightMCPRecorder                     │    │
│  │                                                                              │    │
│  │  ┌────────────────────────────────────────────────────────────────────────┐  │    │
│  │  │  ⚠️  NOT @playwright/mcp MCP server tool                               │  │    │
│  │  │  ⚠️  Our OWN plain Python + Playwright headless DOM crawler            │  │    │
│  │  │      Named "mcp_integration" from original intent — never shipped      │  │    │
│  │  │      as a real MCP server                                               │  │    │
│  │  │                                                                        │  │    │
│  │  │  • async_playwright().chromium.launch(headless=True)                    │  │    │
│  │  │  • page.goto(failing_url)                                               │  │    │
│  │  │  • page.wait_for_load_state('networkidle')                              │  │    │
│  │  │  • page.evaluate("""                                                    │  │    │
│  │  │      [...document.querySelectorAll(                                     │  │    │
│  │  │        'a,button,input,select,textarea,                                 │  │    │
│  │  │         [role],[onclick],[tabindex]'                                    │  │    │
│  │  │      )].map(el => ({                                                    │  │    │
│  │  │        tag:        el.tagName,                                          │  │    │
│  │  │        id:         el.id,                                               │  │    │
│  │  │        title:      el.getAttribute('title'),                            │  │    │
│  │  │        aria_role:  el.getAttribute('role'),                             │  │    │
│  │  │        aria_label: el.getAttribute('aria-label'),                       │  │    │
│  │  │        class:      el.className,                                        │  │    │
│  │  │        text:       el.innerText?.trim(),                                │  │    │
│  │  │        visible:    el.offsetParent !== null                             │  │    │
│  │  │      }))                                                                │  │    │
│  │  │    """)                                                                 │  │    │
│  │  │  • page.on('console', capture errors)                                   │  │    │
│  │  │  • page.on('response', capture failed requests ≥400)                   │  │    │
│  │  │                                                                        │  │    │
│  │  │  Returns page_state:                                                    │  │    │
│  │  │  {                                                                      │  │    │
│  │  │    url:     "https://ecqg-test.fa.us2.oraclecloud.com/...",             │  │    │
│  │  │    title:   "Monitor Processes - Scheduled Processes",                  │  │    │
│  │  │    elements: [                                                          │  │    │
│  │  │      { tag:'a', id:'pt1:_UISmmLink',                                    │  │    │
│  │  │        title:'Navigator', aria_role:'link', visible:true },             │  │    │
│  │  │      { tag:'div', title:'Tools', class:'oj-navlist-item-label' },       │  │    │
│  │  │      { tag:'button', text:'Schedule New Process', role:'button' },      │  │    │
│  │  │      ...all visible interactable elements on this page                  │  │    │
│  │  │    ],                                                                   │  │    │
│  │  │    console_errors: ["ADF_FACES-60097:..."],                             │  │    │
│  │  │    network_failed: []                                                   │  │    │
│  │  │  }                                                                      │  │    │
│  │  └────────────────────────────────────────────────────────────────────────┘  │    │
│  │                                                                              │    │
│  │  STEP 2: Build Heal Prompt                                                   │    │
│  │  ┌────────────────────────────────────────────────────────────────────────┐  │    │
│  │  │  SYSTEM:                                                               │  │    │
│  │  │  "Playwright locator expert. Oracle Fusion ADF context.                │  │    │
│  │  │   Fix ONLY broken locators. Return JSON { step_num: new_locator }.    │  │    │
│  │  │   Do not change any other steps."                                      │  │    │
│  │  │                                                                        │  │    │
│  │  │  USER:                                                                  │  │    │
│  │  │  "Trial run failed:                                                     │  │    │
│  │  │   Error: Timeout 30000ms exceeded                                       │  │    │
│  │  │   locator: xpath=//a[@title='Navigator']                                │  │    │
│  │  │   page: https://ecqg-test.fa.us2.oraclecloud.com/...                   │  │    │
│  │  │                                                                        │  │    │
│  │  │   Current live page elements:                                           │  │    │
│  │  │   [{ tag:'a', id:'pt1:_UISmmLink', title:'Navigator',                  │  │    │
│  │  │      aria_role:'link', visible:true }, ...]                             │  │    │
│  │  │                                                                        │  │    │
│  │  │   Failing step from spec (step 10):                                     │  │    │
│  │  │   await page.locator('xpath=//a[@title=\'Navigator\']').click();        │  │    │
│  │  │                                                                        │  │    │
│  │  │   Fix locator for step 10 only."                                        │  │    │
│  │  └────────────────────────────────────────────────────────────────────────┘  │    │
│  │                                                                              │    │
│  │  STEP 3: CopilotClient → LLM   (YES — LLM IS used for self-healing)         │    │
│  │  POST http://localhost:3030                                                  │    │
│  │  LLM sees: error logs + live page elements + failing locator                 │    │
│  │  LLM returns:                                                                │    │
│  │  { "10": "xpath=//*[@id='pt1:_UISmmLink']" }                                │    │
│  │      ↑ uses id attribute — more stable than title in Oracle ADF              │    │
│  │                                                                              │    │
│  │  STEP 4: Patch spec + persist to locator_cache.json                          │    │
│  │                                                                              │    │
│  │  IN spec_content string:                                                     │    │
│  │  BEFORE: page.locator("xpath=//a[@title='Navigator']").click()              │    │
│  │  AFTER:  page.locator("xpath=//*[@id='pt1:_UISmmLink']").click()            │    │
│  │                                                                              │    │
│  │  app/locator_cache.json (written to disk):                                   │    │
│  │  {                                                                           │    │
│  │    "avr003": {                                                               │    │
│  │      "10": "xpath=//*[@id='pt1:_UISmmLink']"                                │    │
│  │    }                                                                         │    │
│  │  }                                                                           │    │
│  │  → loaded by gather_context() on the NEXT script generation run              │    │
│  │  → prevents same locator failing again                                       │    │
│  │                                                                              │    │
│  │  STEP 5: Retry run_trial() with patched spec                                 │    │
│  │  PASS ✅ → exit loop → return final result to frontend                       │    │
│  │  FAIL ❌ → attempt++ → go back to STEP 1                                     │    │
│  │           (fresh DOM crawl, new heal prompt, new patch)                      │    │
│  │                                                                              │    │
│  │  After 3 failed attempts:                                                    │    │
│  │  return { success:False, attempts:3,                                         │    │
│  │           error:"Could not auto-heal after 3 attempts",                      │    │
│  │           last_error_log:"..." }                                             │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│                                                                                      │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│  FINAL RESPONSE TO FRONTEND                                                          │
│  ══════════════════════════════════════════════════════════════════════════════════  │
│                                                                                      │
│  PASS (no healing needed):                                                           │
│  { success:true, attempts:1, duration_ms:4231 }                                      │
│                                                                                      │
│  PASS (after healing):                                                               │
│  { success:true, attempts:2,                                                         │
│    healed_steps:{ "10":"xpath=//*[@id='pt1:_UISmmLink']" },                         │
│    duration_ms:8932 }                                                                │
│                                                                                      │
│  FAIL (after 3 attempts):                                                            │
│  { success:false, attempts:3,                                                        │
│    error:"Could not auto-heal after 3 attempts",                                     │
│    last_error_log:"Error: Timeout 30000ms exceeded\n  locator:..." }                 │
│                                                                                      │
│  FILES:                                                                              │
│  app/executor.py                   ← run_trial(), subprocess npx playwright test    │
│  app/self_healing_with_mcp.py      ← heal(), 3-attempt retry loop                   │
│  app/recorder/mcp_integration.py   ← PlaywrightMCPRecorder (OUR DOM crawler)        │
│  app/core/llm_client_copilot.py    ← CopilotClient heal prompt → LLM               │
│  app/locator_cache.json            ← persisted healed selectors (per session_id)    │
│  app/api/routers/agentic.py        ← POST /trial endpoint                           │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 12. Self-Healing → Git Push Integration

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                     SELF-HEALING → GIT PUSH HANDOFF                                  │
│                                                                                      │
│  Trial run returned PASS (original or after healing)                                 │
│  { success:true, attempts:N, healed_steps:{...} }                                    │
│         │                                                                            │
│         ▼                                                                            │
│  React UI displays:                                                                  │
│  ✅ Trial passed  │  N locators healed  │  Ready to push to GitHub                   │
│                                                                                      │
│  User clicks "Push to Git"                                                           │
│         │                                                                            │
│  POST /api/agentic/push                                                              │
│  {                                                                                   │
│    repo_dir:       "cloned_repos/playwright-fw",                                     │
│    files: {                                                                          │
│      "src/locators/ScheduledProcessesLocators.ts": "<content>",                      │
│      "src/pages/ScheduledProcessesPage.ts":        "<content>",                      │
│      "tests/scheduledProcesses.spec.ts":           "<content>"                       │
│    },                                                                                │
│    commit_message: "feat(avr003): scheduled processes - create mass additions",      │
│    branch: "main"                                                                    │
│  }                                                                                   │
│         │                                                                            │
│         ▼                                                                            │
│  git_utils.push_to_git()                                                             │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 13. Push to Git

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│                    PUSH TO GIT  —  app/git_utils.py                                  │
│                                                                                      │
│  git_utils.push_to_git(repo_dir, files, commit_message, branch)                      │
│                                                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  1. Write all files to disk inside cloned repo                               │    │
│  │     for relative_path, content in files.items():                             │    │
│  │       full_path = Path(repo_dir) / relative_path                             │    │
│  │       full_path.parent.mkdir(parents=True, exist_ok=True)                    │    │
│  │       full_path.write_text(content, encoding='utf-8')                        │    │
│  │                                                                              │    │
│  │     avr003 files written:                                                    │    │
│  │     cloned_repos/playwright-fw/src/locators/ScheduledProcessesLocators.ts    │    │
│  │     cloned_repos/playwright-fw/src/pages/ScheduledProcessesPage.ts           │    │
│  │     cloned_repos/playwright-fw/tests/scheduledProcesses.spec.ts              │    │
│  │                                                                              │    │
│  │  2. git add .                                                                │    │
│  │     subprocess.run(                                                          │    │
│  │       ["git", "-C", repo_dir, "add", "."],                                   │    │
│  │       capture_output=True, text=True)                                        │    │
│  │                                                                              │    │
│  │  3. git commit                                                               │    │
│  │     subprocess.run(                                                          │    │
│  │       ["git", "-C", repo_dir, "commit", "-m",                                │    │
│  │        "feat(avr003): scheduled processes - create mass additions"],          │    │
│  │       capture_output=True, text=True)                                        │    │
│  │                                                                              │    │
│  │  4. git push                                                                 │    │
│  │     subprocess.run(                                                          │    │
│  │       ["git", "-C", repo_dir, "push", "origin", branch],                    │    │
│  │       capture_output=True, text=True)                                        │    │
│  │                                                                              │    │
│  │  5. Return                                                                   │    │
│  │     { success:True, commit_hash:"abc123f", branch:"main",                   │    │
│  │       files_pushed: ["src/locators/...", "src/pages/...", "tests/..."] }     │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│                                                                                      │
│  FILES:                                                                              │
│  app/git_utils.py            ← push_to_git(), clone_repo(), pull_latest()           │
│  app/api/routers/agentic.py  ← POST /push, POST /clone, GET /repo-info endpoints   │
│  cloned_repos/<repo>/        ← local repo, files written here before push          │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

## 14. Manual Test Case Generation (Parallel Path)

```
┌──────────────────────────────────────────────────────────────────────────────────────┐
│          MANUAL TEST CASES  —  app/test_case_generator.py                            │
│          (runs independently, parallel to script generation)                         │
│                                                                                      │
│  POST /api/test-cases/generate                                                       │
│  Body: { scenario, flow_id }                                                         │
│         │                                                                            │
│         ▼                                                                            │
│  test_case_generator.py::generate(scenario, flow_id)                                 │
│                                                                                      │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  Context from Chroma — THIS PATH DOES USE vector_db                          │    │
│  │  (contrast with script generation which NEVER queries Chroma)                │    │
│  │                                                                              │    │
│  │  app/core/vector_db.py::VectorDBClient.query_where()                         │    │
│  │                                                                              │    │
│  │  query_where(query=scenario, artifact_type="test_case")                      │    │
│  │  → recorder steps ingested from refined.json via recorder_auto_ingest        │    │
│  │                                                                              │    │
│  │  query_where(query=scenario, artifact_type="jira")                           │    │
│  │  → Jira stories ingested via app/ingest.py                                   │    │
│  │                                                                              │    │
│  │  query_where(query=scenario, artifact_type="ui_crawl")                       │    │
│  │  → page element snapshots ingested via app/ingest.py                         │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│         │                                                                            │
│         ▼                                                                            │
│  CopilotClient.chat(messages)                                                        │
│  prompt = scenario + all vector_db context concatenated                              │
│  POST http://localhost:3030                                                          │
│         │                                                                            │
│         ▼                                                                            │
│  map_llm_to_template(llm_response)                                                   │
│  Maps LLM JSON → structured Excel template columns:                                  │
│  ┌──────────────────────────────────────────────────────────────────────────────┐    │
│  │  SL │ Action │ Navigation Steps │ Key Data Element │ Expected Results        │    │
│  │  ─────────────────────────────────────────────────────────────────────────   │    │
│  │   1  │ Login  │ 1. Go to sign-in │ username=admin   │ Welcome page shown     │    │
│  │       │        │ 2. Enter creds   │ password=***     │                        │    │
│  │   2  │ Navigate│ 1. Click Nav     │ -               │ Scheduled Procs page   │    │
│  │       │        │ 2. Click Tools   │                  │ loaded                 │    │
│  │   3  │ Submit │ 1. Schedule New  │ ProcessName=     │ Process created        │    │
│  │       │        │ 2. Search name   │ CreateMassAdd    │ confirmation shown     │    │
│  └──────────────────────────────────────────────────────────────────────────────┘    │
│         │                                                                            │
│         ▼                                                                            │
│  Returns structured test cases → Excel download / React UI display                   │
│                                                                                      │
│  FILES:                                                                              │
│  app/test_case_generator.py     ← generate(), map_llm_to_template()                 │
│  app/core/vector_db.py          ← VectorDBClient.query_where()                      │
│  app/core/llm_client_copilot.py ← CopilotClient.chat()                             │
│  app/api/routers/test_cases.py  ← POST /api/test-cases/generate endpoint           │
│  app/ingest.py                  ← ingests jira/docs/ui_crawl to Chroma             │
│  app/ingestion/ingest_refined_flow.py ← ingests recorder output to Chroma          │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

---

// ...existing code...

## 15. Complete File Reference

```
app/
│
├── recorder/
│   ├── run_minimal_recorder.py        RECORDER — main entry point
│   │     • async_playwright browser launch (headless=False)
│   │     • inject JS event listeners per page load
│   │     • capture click/input/navigate with full element metadata
│   │     • sensitive field masking (type=password, name in list)
│   │     • page navigation tracking (pageId increment)
│   │
│   ├── recorder_auto_ingest.py        RECORDER FINALIZATION
│   │     • deduplicates consecutive identical events
│   │     • assigns sequential step numbers
│   │     • adds default assertConfig per step
│   │     • writes generated_flows/<id>-<id>.refined.json
│   │     • ingests to Chroma (artifact_type="test_case")
│   │
│   ├── metadata_utils.py              SENSITIVE FIELD SANITIZATION
│   │     • sanitize_events()
│   │     • sensitive_fields_masked flag in metadata
│   │
│   └── mcp_integration.py            LIVE DOM CRAWLER (for self-healing)
│         • class PlaywrightMCPRecorder
│         • NOT @playwright/mcp official MCP server
│         • OUR own: headless Chromium + querySelectorAll
│         • capture_page_state(url) → { elements, console_errors, network_failed }
│
├── generators/
│   └── agentic_script_agent.py       SCRIPT GENERATION ORCHESTRATOR
│         • gather_context()           reads .refined.json + locator_cache.json
│         • generate_preview()         prompt → CopilotClient → Markdown preview
│         • generate()                 prompt → CopilotClient → JSON {locators,pages,tests}
│         • _map_files_to_repo()       FrameworkProfile path mapping
│         ⚠️ NO Chroma/vector_db calls in any of these methods
│
├── core/
│   ├── llm_client_copilot.py         LLM CLIENT
│   │     • class CopilotClient
│   │     • chat(messages, stream=False)
│   │     • POST http://localhost:3030/v1/chat/completions
│   │     • env: COPILOT_BRIDGE_URL
│   │     • NO Azure dependencies
│   │
│   └── vector_db.py                  CHROMA VECTOR DB CLIENT
│         • class VectorDBClient
│         • query_where(query, artifact_type, top_k)
│         • get_where(artifact_type, filters)
│         • add_document(source, doc_id, content, metadata)
│         ⚠️ Only used in test_case_generator.py and ingest.py
│         ⚠️ NOT used in agentic_script_agent.py
│
├── api/
│   └── routers/
│       ├── agentic.py                SCRIPT GEN + EXECUTION API
│       │     POST /api/agentic/preview        → generate_preview()
│       │     POST /api/agentic/generate       → generate()
│       │     POST /api/agentic/trial          → run_trial() [+auto heal on fail]
│       │     POST /api/agentic/push           → push_to_git()
│       │     POST /api/agentic/clone          → clone_repo()
│       │     GET  /api/agentic/repo-info      → get_repo_info()
│       │
│       ├── flows.py                  FLOW REVIEW API
│       │     GET  /api/flows/{id}              → read refined.json
│       │     POST /api/flows/{id}/update-step  → write assertConfig to refined.json
│       │     POST /api/flows/{id}/generate-locator → to_union_xpath()
│       │
│       └── test_cases.py            TEST CASE API
│             POST /api/test-cases/generate    → test_case_generator.generate()
│
├── locator_generator.py              SOLIDLOCATOR BUILDER
│     • to_union_xpath(element)
│     • tier order: id → aria_label → title → role+text → text → name
│     • max 4 clauses joined with " | "
│     • returns "xpath=clause1 | clause2 | clause3 | clause4"
│
├── framework_adapter.py              REPO STRUCTURE DISCOVERY
│     • class FrameworkProfile
│     • discover(target_dir)          scans cloned repo dirs
│     • reads playwright.config.ts    → base_url
│     • reads package.json            → @playwright/test version
│     • _map_files_to_repo()          LLM JSON keys → real file paths
│
├── git_utils.py                      ALL GIT OPERATIONS
│     • clone_repo(repo_url, target_dir, branch)   PAT auth embedded in URL
│     • pull_latest(target_dir, branch)
│     • push_to_git(repo_dir, files, commit_msg, branch)
│     • get_repo_info(target_dir)                  → remote/branch/commit
│
├── executor.py                       TRIAL RUN RUNNER
│     • run_trial(spec_content, base_url, browser, session_id)
│     • writes /tmp/<uuid>.spec.ts
│     • subprocess: npx playwright test --reporter=json
│     • returncode != 0 → auto-calls self_healing_with_mcp.heal()
│
├── self_healing_with_mcp.py          AUTO SELF-HEALING ENGINE
│     • heal(session_id, error_logs, failing_url, spec_content)
│     • max 3 retry attempts loop
│     • calls mcp_integration.capture_page_state()    → live DOM elements
│     • calls CopilotClient.chat()                    → healed locators JSON
│     • patches spec_content string with healed locators
│     • writes app/locator_cache.json                 → persists healed selectors
│     • calls run_trial() after each patch
│
├── test_case_generator.py            MANUAL TEST CASE GENERATOR
│     • generate(scenario, flow_id)   queries Chroma + calls LLM
│     • map_llm_to_template()         → Excel-friendly columns
│     ⚠️ THIS file uses Chroma — contrast with agentic_script_agent.py which does NOT
│
├── ingest.py                         GENERAL CHROMA INGESTION
│     • ingest Jira stories           artifact_type="jira"
│     • ingest docs / UI crawl        artifact_type="ui_crawl"
│     • flatten_metadata()            flatten lists/dicts before ingest
│
├── ingestion/
│   └── ingest_refined_flow.py        RECORDER OUTPUT → CHROMA
│         • called by recorder_auto_ingest after recording session
│         • artifact_type="test_case"
│         • content = flattened steps from refined.json
│
├── locator_cache.json                HEALED LOCATORS PERSISTENT STORE
│     {
│       "avr003": {
│         "10": "xpath=//*[@id='pt1:_UISmmLink']"
│       }
│     }
│     → loaded by gather_context() at start of NEXT generation run
│     → overrides assertConfig.xpath for healed steps
│     → prevents same locator from failing in future
│
└── generated_flows/
    └── <id>-<id>.refined.json        CENTRAL ARTIFACT — source of truth
          • written by recorder_auto_ingest.py after recording
          • updated by flows.py /update-step when user edits assertConfig
          • read ONLY by agentic_script_agent.gather_context() for generation
          • NOT replaced or overwritten by self-healing (locator_cache used instead)

frontend/
└── src/
    ├── screens/                      REACT COMPONENTS PER FEATURE AREA
    │   ├── RecorderScreen            start/stop recorder, display live steps
    │   ├── StepReviewScreen          per-step assertConfig editing panel
    │   ├── ScriptGenScreen           preview + generate + push flow UI
    │   └── TestCaseScreen            manual test case generation UI
    │
    └── api/                          HTTP CLIENTS CALLING FASTAPI BACKEND
        ├── flows.ts                  GET/POST /api/flows/*
        ├── agentic.ts                POST /api/agentic/*
        └── testCases.ts              POST /api/test-cases/*

External Services:
  vscode-copilot-bridge    npm package, separate process, port 3030
                           proxies to GitHub Copilot API
                           all LLM calls route through here
                           env var: COPILOT_BRIDGE_URL

  Chroma                   embedded vector DB, stored in vector_store/
                           used by: test_case_generator + ingest ONLY
                           NOT used by: agentic_script_agent (script gen path)

  Oracle Fusion App        ecqg-test.fa.us2.oraclecloud.com
                           target under test (recorder + self-healing DOM crawl)

  GitHub Repo              target for generated TypeScript file push
                           accessed via PAT embedded in git clone URL
```

---

## 16. Key Facts Verified from Actual Code

| # | Fact | Detail |
|---|------|--------|
| 1 | **Chroma NOT used in script generation** | `gather_context()` reads `.refined.json` from disk only — zero `query_where` calls anywhere in `agentic_script_agent.py` |
| 2 | **Chroma IS used in test case generation** | `test_case_generator.py` calls `query_where()` for `artifact_type=test_case`, `jira`, and `ui_crawl` before calling LLM |
| 3 | **LLM does NOT choose selectors** | Locators are resolved in Step Review and stored in `assertConfig.xpath` — LLM receives exact strings and only wraps them in TypeScript class structure |
| 4 | **LLM IS used in self-healing** | `CopilotClient.chat()` is called inside `self_healing_with_mcp.heal()` — receives live DOM elements + error log, returns `{ step_num: healed_locator }` JSON |
| 5 | **No heal button exists** | Healing auto-triggers inside `executor.run_trial()` on `returncode != 0` — no separate endpoint, no user action required |
| 6 | **`mcp_integration.py` is our own crawler** | Plain Python + `async_playwright`, named "mcp_integration" from original intent — NOT `@playwright/mcp` official MCP server, NOT MCP protocol |
| 7 | **OTP/MFA steps excluded from generation** | Steps 4–9 in avr003 have `skipStep=true` — filtered in `gather_context()`, never appear in generated TypeScript |
| 8 | **Healed locators persist across runs** | `locator_cache.json` written after each successful heal, loaded at start of `gather_context()` on next generation run |
| 9 | **PAT auth embedded in clone URL** | `https://<PAT>@github.com/org/repo.git` — no SSH keys, no credential store |
| 10 | **No Azure anywhere** | `vscode-copilot-bridge` at `localhost:3030` — pure GitHub Copilot proxy, `COPILOT_BRIDGE_URL` env var |
| 11 | **FrameworkProfile NOT in LLM prompt** | Repo structure discovery used only for `_map_files_to_repo()` after LLM responds — file paths resolved post-generation |
| 12 | **`.refined.json` is the only input to script generation** | No Jira, no vector DB, no repo scaffold read — just the refined flow JSON with `assertConfig` per step |
| 13 | **Self-healing max 3 attempts** | `for attempt in range(1, 4)` — each attempt does a fresh live DOM crawl + new LLM heal prompt + new spec patch |
| 14 | **solidLocator = union XPath** | `to_union_xpath()` builds up to 4 XPath clauses joined by ` \| ` — Playwright evaluates left to right, uses first match |
| 15 | **Trial run uses `npx playwright test`** | `subprocess.run(["npx", "playwright", "test", spec_path, "--reporter=json", "--browser=chromium"])` — runs against live Oracle Fusion environment |
