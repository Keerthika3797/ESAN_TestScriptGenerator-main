/**
 * StepReviewTable
 *
 * Shows every recorded step after recording finishes.
 * For each step the user can:
 *   1. Pick which locator strategy to use (from recorded options only)
 *   2. Mark the step as an assertion + provide TEST_DATA key / match type
 *   3. Skip a step that was recorded by mistake
 *
 * On save → POST /api/flows/{flowId}/review writes assertConfig into the refined JSON.
 * The LLM code-generator then reads those confirmed values — no hallucination.
 */

import React, { useState, useEffect, useRef } from "react";
import { apiClient } from "../api/client";

// ── Types ─────────────────────────────────────────────────────────────────────

export interface SelectorOption {
  value: string;       // key: byRole | byLabel | byTestId | byText | automationId | css | xpath
  label: string;       // shown in dropdown
  code: string;        // actual locator string
  stability: "high" | "medium" | "low";
}

export interface AssertConfig {
  skipStep: boolean;
  isAssertion: boolean;
  locatorPreference: string;
  testDataKey?: string;
  matchType?: string;
  description?: string;
}

export interface ReviewStep {
  step: number;
  action: string;
  visibleText?: string;
  pageTitle?: string;
  pageUrl?: string;
  selectorOptions: SelectorOption[];
  assertConfig?: AssertConfig;
}

interface Props {
  flowId: string;
  onSaved?: () => void;
  onSkip?: () => void;
}

const MATCH_TYPES = ["containsText", "hasText", "toBeVisible"] as const;

const defaultConfig = (opts: SelectorOption[]): AssertConfig => ({
  skipStep: false,
  isAssertion: false,
  locatorPreference: opts.find((o) => o.stability === "high")?.value ?? opts[0]?.value ?? "",
  testDataKey: "",
  matchType: "containsText",
  description: "",
});

// ── Component ─────────────────────────────────────────────────────────────────

export const StepReviewTable: React.FC<Props> = ({ flowId, onSaved, onSkip }) => {
  const [steps, setSteps] = useState<ReviewStep[]>([]);
  const [reviews, setReviews] = useState<Record<number, AssertConfig>>({});
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [savedMsg, setSavedMsg] = useState("");
  const [error, setError] = useState("");
  // Retry state while finalization is still running in the background
  const [retryCount, setRetryCount] = useState(0);
  const [retrying, setRetrying] = useState(false);
  const retryTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const MAX_RETRIES = 15; // 15 × 3s = 45s max wait

  const loadSteps = async (attempt: number) => {
    if (!flowId) return;
    setLoading(attempt === 0);
    setRetrying(attempt > 0);
    setError("");
    let retryScheduled = false;
    try {
      const { data } = await apiClient.get(
        `/api/flows/${encodeURIComponent(flowId)}/steps`
      );
      const loaded: ReviewStep[] = data.steps ?? [];
      if (loaded.length === 0 && attempt < MAX_RETRIES) {
        // Steps not available yet — schedule retry
        retryScheduled = true;
        retryTimerRef.current = setTimeout(() => setRetryCount((c) => c + 1), 3000);
        return;
      }
      setSteps(loaded);
      setReviews(
        Object.fromEntries(
          loaded.map((s) => [
            s.step,
            s.assertConfig ?? defaultConfig(s.selectorOptions),
          ])
        )
      );
    } catch (e: any) {
      const status = e?.response?.status;
      const detail = e?.response?.data?.detail ?? e?.message ?? String(e);
      if ((status === 404 || status === 422 || !status) && attempt < MAX_RETRIES) {
        // Refined JSON not ready yet — retry silently
        retryScheduled = true;
        retryTimerRef.current = setTimeout(() => setRetryCount((c) => c + 1), 3000);
      } else {
        setError(detail);
      }
    } finally {
      setLoading(false);
      // Keep retrying=true while the wait timer is running so the spinner stays visible
      if (!retryScheduled) setRetrying(false);
    }
  };

  useEffect(() => {
    loadSteps(retryCount);
    return () => {
      if (retryTimerRef.current) clearTimeout(retryTimerRef.current);
    };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [flowId, retryCount]);

  const update = (stepNum: number, field: keyof AssertConfig, value: string | boolean) =>
    setReviews((prev) => ({
      ...prev,
      [stepNum]: { ...prev[stepNum], [field]: value },
    }));

  const handleSave = async () => {
    setSaving(true);
    setSavedMsg("");
    try {
      await apiClient.post(`/api/flows/${encodeURIComponent(flowId)}/review`, {
        flowId,
        reviews: Object.entries(reviews).map(([step, cfg]) => ({
          step: Number(step),
          assertConfig: cfg,
        })),
      });
      setSavedMsg("✓ Saved — ready to generate script");
      onSaved?.();
    } catch (e: any) {
      setSavedMsg(`❌ Save failed: ${e?.response?.data?.detail ?? e?.message ?? String(e)}`);
    } finally {
      setSaving(false);
    }
  };

  if (loading || retrying)
    return (
      <div style={banner()}>
        <span style={{ display: "inline-flex", alignItems: "center", gap: 10, color: "#93c5fd" }}>
          <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
            style={{ animation: "spin 1s linear infinite" }}>
            <path d="M21 12a9 9 0 1 1-6.219-8.56" />
          </svg>
          <style>{"@keyframes spin{from{transform:rotate(0deg)}to{transform:rotate(360deg)}}"}</style>
          {retryCount === 0
            ? `Loading steps for ${flowId}…`
            : `Waiting for finalization… (attempt ${retryCount}/${MAX_RETRIES})`}
        </span>
        {retryCount > 3 && onSkip && (
          <button onClick={onSkip} style={{ marginLeft: 16, textDecoration: "underline", background: "none", border: "none", cursor: "pointer", color: "#93c5fd" }}>
            Skip Review →
          </button>
        )}
      </div>
    );
  if (error)
    return (
      <div style={{ ...banner(), borderColor: "rgba(239,68,68,0.4)", background: "rgba(127,29,29,0.3)" }}>
        <span style={{ color: "#fca5a5" }}>Error loading steps: {error}</span>
        {onSkip && (
          <button onClick={onSkip} style={{ marginLeft: 16, textDecoration: "underline", background: "none", border: "none", cursor: "pointer", color: "#fca5a5" }}>
            Skip Review →
          </button>
        )}
      </div>
    );
  if (!steps.length)
    return (
      <div style={banner()}>
        <span style={{ color: "#94a3b8" }}>No steps found for flow "{flowId}" yet — the refined JSON may still be processing.</span>
        {onSkip && (
          <button onClick={onSkip} style={{ marginLeft: 16, textDecoration: "underline", background: "none", border: "none", cursor: "pointer", color: "#93c5fd" }}>
            Proceed without review →
          </button>
        )}
      </div>
    );

  return (
    <div style={{
      background: "linear-gradient(135deg, rgba(15,23,42,0.97) 0%, rgba(30,58,138,0.45) 100%)",
      backdropFilter: "blur(20px)",
      border: "2px solid rgba(59,130,246,0.35)",
      borderRadius: 20,
      padding: "22px 26px 18px",
      boxShadow: "0 8px 40px rgba(0,0,0,0.5), inset 0 1px 0 rgba(255,255,255,0.05)",
    }}>
      {/* Info bar */}
      <div style={banner()}>
        <strong style={{ color: "#93c5fd" }}>Review recorded steps.</strong>{" "}
        <span>Only selectors captured during recording are shown. Pick the most stable locator, mark assertions, or skip accidental steps.</span>
        <br />
        <span style={{ fontSize: 11, color: "rgba(147,197,253,0.7)" }}>
          Dynamic assertions use <code style={{ background: "rgba(59,130,246,0.2)", padding: "1px 5px", borderRadius: 3 }}>dataRow[key]</code>
          {" "}·{" "}
          Static assertions (no key) use <code style={{ background: "rgba(59,130,246,0.2)", padding: "1px 5px", borderRadius: 3 }}>getByText + toBeVisible()</code>
        </span>
      </div>

      <div style={{
        overflowX: "auto",
        overflowY: "auto",
        maxHeight: 430,
        borderRadius: 12,
        border: "1px solid rgba(59,130,246,0.25)",
        boxShadow: "inset 0 2px 10px rgba(0,0,0,0.3)",
      }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13, minWidth: 900 }}>
          <thead>
            <tr style={{ background: "rgba(10,15,40,0.98)", position: "sticky", top: 0, zIndex: 2, boxShadow: "0 2px 8px rgba(0,0,0,0.5)" }}>
              <th style={th}>Step</th>
              <th style={th}>Action</th>
              <th style={th}>Page</th>
              <th style={th}>Recorded Text</th>
              <th style={th}>Locator to Use</th>
              <th style={th}>Selected Locator</th>
              <th style={th}>Assertion?</th>
              <th style={th}>TD Key</th>
              <th style={th}>Match</th>
              <th style={th}>Skip</th>
            </tr>
          </thead>
          <tbody>
            {steps.map((s) => {
              const cfg = reviews[s.step];
              const isSkip = cfg?.skipStep ?? false;
              const isAssert = cfg?.isAssertion ?? false;
              const opts = s.selectorOptions;
              const selected =
                opts.find((o) => o.value === cfg?.locatorPreference) ?? opts[0];

              return (
                <tr key={s.step} style={rowStyle(isSkip, isAssert)}>
                  {/* Step # */}
                  <td style={{ ...td, fontWeight: 700, color: "#64748b", width: 40 }}>
                    {s.step}
                  </td>

                  {/* Action badge */}
                  <td style={{ ...td, width: 70 }}>
                    <span style={actionBadge(s.action, isSkip, isAssert)}>
                      {isSkip ? "skip" : isAssert ? "assert" : s.action}
                    </span>
                  </td>

                  {/* Page (trimmed) */}
                  <td style={{ ...td, maxWidth: 130, fontSize: 11, color: "#64748b" }}>
                    {(s.pageTitle ?? "").replace(" - Workday", "").replace(" - Oracle", "")}
                  </td>

                  {/* Recorded visible text — read-only */}
                  <td style={{ ...td, maxWidth: 160 }}>
                    <div style={scrollBox}>
                      {s.visibleText?.trim() || <em style={{ color: "#94a3b8" }}>—</em>}
                    </div>
                  </td>

                  {/* ── Locator dropdown — recorded options only ─────── */}
                  <td style={{ ...td, minWidth: 150 }}>
                    {opts.length > 0 ? (
                      <>
                        <select
                          disabled={isSkip}
                          value={cfg?.locatorPreference ?? opts[0]?.value}
                          onChange={(e) => update(s.step, "locatorPreference", e.target.value)}
                          style={{
                            ...selectStyle(isSkip),
                            borderColor: isSkip
                              ? "rgba(100,116,139,0.3)"
                              : selected?.stability === "high"
                              ? "rgba(34,197,94,0.6)"
                              : selected?.stability === "medium"
                              ? "rgba(234,179,8,0.6)"
                              : "rgba(239,68,68,0.6)",
                          }}
                        >
                          {opts.map((o) => (
                            <option key={o.value} value={o.value}>
                              {o.label}
                              {o.stability === "high"
                                ? " ✓"
                                : o.stability === "medium"
                                ? " ~"
                                : " ✗"}
                            </option>
                          ))}
                        </select>
                        {/* Stability pill */}
                        {selected && !isSkip && (
                          <span style={stabilityPill(selected.stability)}>
                            {selected.stability}
                          </span>
                        )}
                      </>
                    ) : (
                      <span style={{ color: "#ef4444", fontSize: 11 }}>⚠ no selector</span>
                    )}
                  </td>

                  {/* ── Selected locator code ─────────────────────────── */}
                  <td style={{ ...td, maxWidth: 280 }}>
                    {isSkip ? (
                      <code style={codeStyle("low")}>// skipped</code>
                    ) : selected ? (
                      <code style={codeStyle(selected.stability)}>{selected.code}</code>
                    ) : (
                      <span style={{ color: "#94a3b8" }}>—</span>
                    )}
                  </td>

                  {/* Assertion Yes / No */}
                  <td style={{ ...td, width: 120 }}>
                    <select
                      disabled={isSkip}
                      value={isAssert ? "yes" : "no"}
                      onChange={(e) =>
                        update(s.step, "isAssertion", e.target.value === "yes")
                      }
                      style={{
                        ...selectStyle(isSkip),
                        background: isAssert ? "rgba(234,179,8,0.15)" : "rgba(15,23,42,0.8)",
                        color: isAssert ? "#fde047" : "#e2e8f0",
                        borderColor: isAssert ? "rgba(234,179,8,0.5)" : "rgba(59,130,246,0.3)",
                        fontWeight: isAssert ? 700 : 400,
                      }}
                    >
                      <option value="no">No</option>
                      <option value="yes">Yes — assert</option>
                    </select>
                  </td>

                  {/* Test Data Key */}
                  <td style={{ ...td, width: 130 }}>
                    <input
                      disabled={isSkip || (!isAssert && s.action !== "input")}
                      placeholder={
                        s.action === "input"
                          ? "e.g. username"
                          : isAssert
                          ? "e.g. employeeType"
                          : "—"
                      }
                      value={cfg?.testDataKey ?? ""}
                      onChange={(e) => update(s.step, "testDataKey", e.target.value)}
                      style={inputStyle(isSkip || (!isAssert && s.action !== "input"))}
                    />
                  </td>

                  {/* Match Type */}
                  <td style={{ ...td, width: 130 }}>
                    <select
                      disabled={isSkip || !isAssert}
                      value={cfg?.matchType ?? "containsText"}
                      onChange={(e) => update(s.step, "matchType", e.target.value)}
                      style={selectStyle(isSkip || !isAssert)}
                    >
                      {MATCH_TYPES.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  </td>

                  {/* Skip dropdown */}
                  <td style={{ ...td, width: 110 }}>
                    <select
                      value={isSkip ? "skip" : "include"}
                      onChange={(e) =>
                        update(s.step, "skipStep", e.target.value === "skip")
                      }
                      style={{
                        ...selectStyle(false),
                        background: isSkip ? "rgba(127,29,29,0.3)" : "rgba(15,23,42,0.8)",
                        color: isSkip ? "#fca5a5" : "#e2e8f0",
                        borderColor: isSkip ? "rgba(239,68,68,0.5)" : "rgba(59,130,246,0.3)",
                        fontWeight: isSkip ? 700 : 400,
                      }}
                    >
                      <option value="include">Include</option>
                      <option value="skip">Skip</option>
                    </select>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {/* Save bar */}
      <div
        style={{
          marginTop: 16,
          display: "flex",
          alignItems: "center",
          gap: 14,
          padding: "12px 16px",
          background: "rgba(15,23,42,0.6)",
          borderRadius: 10,
          border: "1px solid rgba(59,130,246,0.2)",
        }}
      >
        <button
          onClick={handleSave}
          disabled={saving}
          style={saveBtnStyle(saving)}
        >
          {saving ? "Saving…" : "Save & Generate Script"}
        </button>
        {onSkip && (
          <button
            onClick={onSkip}
            style={{
              padding: "10px 20px",
              borderRadius: 6,
              border: "1px solid #475569",
              background: "transparent",
              color: "#94a3b8",
              fontSize: 13,
              fontWeight: 600,
              cursor: "pointer",
            }}
          >
            Skip Review →
          </button>
        )}
        {savedMsg && (
          <span
            style={{
              fontWeight: 600,
              fontSize: 13,
              color: savedMsg.startsWith("✓") ? "#86efac" : "#fca5a5",
            }}
          >
            {savedMsg}
          </span>
        )}
        <span style={{ marginLeft: "auto", color: "rgba(148,163,184,0.7)", fontSize: 11 }}>
          ✓ stable &nbsp;~ medium &nbsp;✗ fragile &nbsp;|  🟡 Assert &nbsp;⚪︎ Action &nbsp;⚫ Skipped
        </span>
      </div>
    </div>
  );
};

// ── Shared styles — dark glassmorphism theme ─────────────────────────────────

const th: React.CSSProperties = {
  padding: "10px 12px",
  textAlign: "left",
  borderBottom: "1px solid rgba(59,130,246,0.35)",
  borderRight: "1px solid rgba(59,130,246,0.1)",
  fontWeight: 700,
  whiteSpace: "nowrap",
  fontSize: 12,
  color: "#93c5fd",
  letterSpacing: "0.04em",
  textTransform: "uppercase",
};

const td: React.CSSProperties = {
  padding: "7px 10px",
  verticalAlign: "middle",
  borderRight: "1px solid rgba(59,130,246,0.08)",
};

const scrollBox: React.CSSProperties = {
  maxHeight: 44,
  overflowY: "auto",
  whiteSpace: "pre-wrap",
  fontSize: 11,
  color: "#cbd5e1",
  background: "rgba(15,23,42,0.5)",
  padding: "2px 5px",
  borderRadius: 4,
  border: "1px solid rgba(59,130,246,0.15)",
};

const rowStyle = (
  isSkip: boolean,
  isAssert: boolean
): React.CSSProperties => ({
  borderBottom: "1px solid rgba(59,130,246,0.12)",
  background: isSkip
    ? "rgba(100,116,139,0.08)"
    : isAssert
    ? "rgba(234,179,8,0.07)"
    : "rgba(15,23,42,0.55)",
  opacity: isSkip ? 0.55 : 1,
  transition: "background 0.15s",
});

const codeStyle = (
  stability: "high" | "medium" | "low"
): React.CSSProperties => ({
  display: "block",
  fontSize: 11,
  whiteSpace: "pre-wrap",
  wordBreak: "break-all",
  padding: "4px 8px",
  borderRadius: 5,
  borderLeft: `3px solid ${
    stability === "high" ? "#22c55e" : stability === "medium" ? "#eab308" : "#ef4444"
  }`,
  background:
    stability === "high"
      ? "rgba(34,197,94,0.1)"
      : stability === "medium"
      ? "rgba(234,179,8,0.1)"
      : "rgba(239,68,68,0.1)",
  color:
    stability === "high"
      ? "#86efac"
      : stability === "medium"
      ? "#fde047"
      : "#fca5a5",
  fontFamily: "monospace",
});

const actionBadge = (
  action: string,
  isSkip: boolean,
  isAssert: boolean
): React.CSSProperties => ({
  padding: "2px 8px",
  borderRadius: 5,
  fontSize: 11,
  fontWeight: 700,
  letterSpacing: "0.03em",
  background: isSkip
    ? "rgba(100,116,139,0.25)"
    : isAssert
    ? "rgba(234,179,8,0.2)"
    : action === "input"
    ? "rgba(59,130,246,0.25)"
    : "rgba(14,165,233,0.2)",
  color: isSkip
    ? "#94a3b8"
    : isAssert
    ? "#fde047"
    : action === "input"
    ? "#93c5fd"
    : "#7dd3fc",
  border: `1px solid ${
    isSkip
      ? "rgba(100,116,139,0.3)"
      : isAssert
      ? "rgba(234,179,8,0.35)"
      : action === "input"
      ? "rgba(59,130,246,0.35)"
      : "rgba(14,165,233,0.3)"
  }`,
});

const selectStyle = (disabled: boolean): React.CSSProperties => ({
  width: "100%",
  border: `1px solid ${disabled ? "rgba(59,130,246,0.15)" : "rgba(59,130,246,0.4)"}`,
  borderRadius: 5,
  padding: "4px 7px",
  fontSize: 12,
  background: disabled ? "rgba(15,23,42,0.3)" : "rgba(15,23,42,0.8)",
  color: disabled ? "rgba(148,163,184,0.5)" : "#e2e8f0",
  cursor: disabled ? "default" : "pointer",
  outline: "none",
});

const inputStyle = (disabled: boolean): React.CSSProperties => ({
  width: "100%",
  border: `1px solid ${disabled ? "rgba(59,130,246,0.15)" : "rgba(59,130,246,0.4)"}`,
  borderRadius: 5,
  padding: "4px 7px",
  fontSize: 12,
  background: disabled ? "rgba(15,23,42,0.3)" : "rgba(15,23,42,0.8)",
  color: disabled ? "rgba(148,163,184,0.5)" : "#e2e8f0",
  outline: "none",
});

const stabilityPill = (
  stability: "high" | "medium" | "low"
): React.CSSProperties => ({
  display: "inline-block",
  marginTop: 3,
  fontSize: 9,
  fontWeight: 700,
  padding: "1px 6px",
  borderRadius: 4,
  background:
    stability === "high"
      ? "rgba(34,197,94,0.15)"
      : stability === "medium"
      ? "rgba(234,179,8,0.15)"
      : "rgba(239,68,68,0.15)",
  color:
    stability === "high"
      ? "#86efac"
      : stability === "medium"
      ? "#fde047"
      : "#fca5a5",
  border: `1px solid ${
    stability === "high"
      ? "rgba(34,197,94,0.3)"
      : stability === "medium"
      ? "rgba(234,179,8,0.3)"
      : "rgba(239,68,68,0.3)"
  }`,
});

const saveBtnStyle = (disabled: boolean): React.CSSProperties => ({
  background: disabled
    ? "rgba(100,116,139,0.4)"
    : "linear-gradient(135deg, #1d4ed8 0%, #2563eb 100%)",
  color: disabled ? "#94a3b8" : "white",
  border: `1px solid ${disabled ? "rgba(100,116,139,0.3)" : "rgba(59,130,246,0.5)"}`,
  borderRadius: 8,
  padding: "9px 30px",
  cursor: disabled ? "default" : "pointer",
  fontWeight: 600,
  fontSize: 14,
  boxShadow: disabled ? "none" : "0 0 16px rgba(37,99,235,0.4)",
  transition: "all 0.2s",
});

const banner = (): React.CSSProperties => ({
  marginBottom: 14,
  padding: "10px 16px",
  background: "rgba(30,58,138,0.35)",
  backdropFilter: "blur(12px)",
  borderRadius: 10,
  border: "1px solid rgba(59,130,246,0.3)",
  fontSize: 13,
  color: "#bfdbfe",
  lineHeight: 1.6,
});
