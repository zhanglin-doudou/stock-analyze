import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { isApiProblemError, newIdempotencyKey } from "@sa/api-client";
import type {
  BenchmarkOptionOut,
  BillDataResetOut,
  CreatedPatToken,
  Job,
  PatToken,
  SectorCatalogItem,
  SettingsOut,
  SettingsPatchIn,
  UserBrief,
} from "@sa/api-client";
import { api } from "../client";
import { cacheSettings, clearSettingsCache, fetchSettings, saveSettings } from "../data/settings";
import { queryClient } from "../data/queryClient";
import { formatChatDateTime } from "../lib/datetime";
import { clearSession, isAuthenticated } from "../store/session";
import { DataTable, type DataTableColumn } from "../ui/DataTable";
import { ProblemView, toProblem } from "../ui/Problem";
import { toast } from "../ui/Toast";
import {
  loadPreferences,
  updatePreferences,
  type Density,
  type Preferences,
  type Theme,
  type TrendColor,
} from "../theme/theme";
import "./settings.css";

const DENSITY_OPTIONS: Array<{ value: Density; label: string; hint: string }> = [
  { value: "cozy", label: "舒适", hint: "表头/行高更大，适合长时间阅读" },
  { value: "compact", label: "紧凑", hint: "一屏更多行，适合密集列表" },
];

const THEME_OPTIONS: Array<{ value: Theme; label: string; hint: string }> = [
  { value: "light", label: "浅色", hint: "纸感浅色（默认）" },
  { value: "dark", label: "深色", hint: "暗色高对比，适合夜间复盘" },
  { value: "system", label: "跟随系统", hint: "跟随操作系统浅色/深色偏好" },
];

const BENCHMARK_KIND_LABELS: Record<string, string> = {
  index: "指数",
  etf: "ETF",
  stock: "个股",
};
const BENCHMARK_BASIS_LABELS: Record<string, string> = {
  total_return: "全收益",
  price: "价格（不含分红）",
  price_proxy: "价格代理（不含分红）",
};
const BENCHMARK_STATUS_LABELS: Record<string, string> = {
  ok: "可用",
  unavailable: "数据不可用",
  stale: "行情滞后",
  delisted: "已退市",
  not_found: "目录中不存在",
  catalog_missing: "证券目录未同步",
  catalog_stale: "目录为上次快照",
};

function benchmarkKindLabel(value: string | null | undefined): string {
  if (!value) return "类型未知";
  return BENCHMARK_KIND_LABELS[value] ?? value;
}

function benchmarkBasisLabel(value: string | null | undefined): string {
  if (!value) return "口径未知";
  return BENCHMARK_BASIS_LABELS[value] ?? value;
}

function benchmarkStatusLabel(value: string): string {
  return BENCHMARK_STATUS_LABELS[value] ?? value;
}

/** `idx:000300` → `{ prefix: "idx", code: "000300" }`；历史别名无前缀。 */
function splitInstrumentId(instrumentId: string): { prefix: string; code: string } {
  const index = instrumentId.indexOf(":");
  if (index <= 0) return { prefix: "", code: instrumentId };
  return { prefix: instrumentId.slice(0, index), code: instrumentId.slice(index + 1) };
}

function coverageText(value: number | null | undefined): string {
  return value == null ? "—" : `${value}%`;
}

const TREND_OPTIONS: Array<{ value: TrendColor; label: string; hint: string }> = [
  { value: "red-up", label: "红涨绿跌", hint: "A 股惯例（默认）" },
  { value: "green-up", label: "绿涨红跌", hint: "国际惯例 / 个人习惯" },
];

/** 账单旗标阈值：表单值全部是后端给的字符串，前端不解析成数字。 */
const BILL_FIELDS = [
  {
    form: "near",
    api: "near_equal_tolerance_pct",
    label: "近似等价容差",
    hint: "状态桶边界：价差在此范围内视为「近似等价」，决定加仓/减仓是否判为等价。",
  },
  {
    form: "chase",
    api: "chase_margin_pct",
    label: "追高阈值",
    hint: "买入价高于取窗内最低价超过该幅度时判为「追高」。",
  },
  {
    form: "stop",
    api: "stop_loss_margin_pct",
    label: "止损偏离",
    hint: "卖出价低于持仓均价且破位超过该幅度判为「止损」；破位但未低于均价归「回撤卖出」。",
  },
  {
    form: "short",
    api: "short_term_margin_pct",
    label: "短期阈值",
    hint: "即时/短期抄底、被套、逃顶、卖飞共用的幅度门槛。",
  },
] as const;

/** 后端只接受 `x.xx%`；仅做形状提示，范围仍由后端校验。 */
const BILL_PATTERN = /^\d{1,2}\.\d{2}%$/;

const WINDOW_OPTIONS = ["1", "2", "3", "5", "10", "20"];

const GROUP_LABELS: Record<string, string> = {
  bill: "账单旗标阈值",
  sessions: "行情时段",
  concept: "概念过滤",
  llm: "助手模型",
  report_auto: "自动报告",
};

const CONCEPT_MODES: Array<{ value: "off" | "hide" | "exclude"; label: string; hint: string }> = [
  { value: "off", label: "关闭", hint: "概念板块按全量参与统计（默认）。" },
  { value: "hide", label: "仅隐藏", hint: "从概念页与图表隐藏被排除的概念，汇总口径不变。" },
  { value: "exclude", label: "不参与统计", hint: "被排除概念不计入覆盖与集中度，并保留未分类与提示文案。" },
];

interface BillForm {
  near: string;
  chase: string;
  stop: string;
  short: string;
  window: string;
}

interface SessionRow {
  open: string;
  close: string;
}

interface SessionsForm {
  rows: SessionRow[];
  dataReadyAfter: string;
  noticeEnabled: boolean;
}

interface ConceptEntry {
  code: string;
  name: string;
  resolved: boolean;
}

interface ConceptForm {
  mode: "off" | "hide" | "exclude";
  excluded: ConceptEntry[];
}

function billFormOf(settings: SettingsOut): BillForm {
  return {
    near: settings.bill_flags.near_equal_tolerance_pct,
    chase: settings.bill_flags.chase_margin_pct,
    stop: settings.bill_flags.stop_loss_margin_pct,
    short: settings.bill_flags.short_term_margin_pct,
    window: settings.bill_flags.window_trading_days,
  };
}

function sessionsFormOf(settings: SettingsOut): SessionsForm {
  return {
    rows: settings.market_sessions.sessions.map((item) => ({ open: item.open, close: item.close })),
    dataReadyAfter: settings.market_sessions.data_ready_after,
    noticeEnabled: settings.market_sessions.session_notice_enabled,
  };
}

function conceptFormOf(settings: SettingsOut): ConceptForm {
  return {
    mode: settings.concept_filters.mode,
    excluded: (settings.concept_filters.excluded ?? []).map((item) => ({
      code: item.code,
      name: item.name,
      resolved: item.resolved,
    })),
  };
}

/** 助手模型：空 provider/model = 跟随部署默认（后端 llm 组语义）。 */
interface LlmForm {
  provider: string;
  model: string;
}

function llmFormOf(settings: SettingsOut): LlmForm {
  return {
    provider: settings.llm.provider ?? "",
    model: settings.llm.model ?? "",
  };
}

/** 自动报告开关（默认关；后端 report_auto 组）。 */
interface ReportAutoForm {
  monthly_enabled: boolean;
  annual_enabled: boolean;
}

function reportAutoFormOf(settings: SettingsOut): ReportAutoForm {
  return {
    monthly_enabled: settings.report_auto.monthly_enabled,
    annual_enabled: settings.report_auto.annual_enabled,
  };
}

function sameCodes(left: ConceptEntry[], right: ConceptEntry[]): boolean {
  if (left.length !== right.length) return false;
  const a = left.map((item) => item.code).sort();
  const b = right.map((item) => item.code).sort();
  return a.every((code, index) => code === b[index]);
}

/** 时段的前端预校验（后端仍会再校验一次）。 */
function validateSessions(form: SessionsForm): string | null {
  if (form.rows.length < 1 || form.rows.length > 2) return "交易时段需为 1~2 段";
  let previousClose = "";
  for (const row of form.rows) {
    if (!row.open || !row.close) return "请填写完整的开盘/收盘时间";
    if (row.open >= row.close) return "开盘时间必须早于收盘时间";
    if (previousClose && row.open < previousClose) return "时段需按时间升序且不能重叠";
    previousClose = row.close;
  }
  if (previousClose && form.dataReadyAfter < previousClose) {
    return "盘后就绪时间不能早于收盘时间";
  }
  return null;
}

export function Settings() {
  const [tokens, setTokens] = useState<PatToken[]>([]);
  const [created, setCreated] = useState<CreatedPatToken | null>(null);
  const [error, setError] = useState<unknown>(null);
  const [name, setName] = useState("");
  const [read, setRead] = useState(true);
  const [write, setWrite] = useState(false);
  const [busy, setBusy] = useState(false);
  const [preferences, setPreferences] = useState<Preferences>(() => loadPreferences());

  // 个人信息（API-005/121）：邮箱、昵称、最近登录时间。
  const [profile, setProfile] = useState<UserBrief | null>(null);
  const [profileLoading, setProfileLoading] = useState<boolean>(() => isAuthenticated());
  const [profileError, setProfileError] = useState<unknown>(null);
  const [nickname, setNickname] = useState("");
  const [nicknameSaving, setNicknameSaving] = useState(false);
  const [nicknameError, setNicknameError] = useState<unknown>(null);

  const [settings, setSettings] = useState<SettingsOut | null>(null);
  const [settingsLoading, setSettingsLoading] = useState<boolean>(() => isAuthenticated());
  const [settingsError, setSettingsError] = useState<unknown>(null);
  const [saveError, setSaveError] = useState<unknown>(null);
  const [saving, setSaving] = useState<string | null>(null);

  const [bill, setBill] = useState<BillForm | null>(null);
  const [sessions, setSessions] = useState<SessionsForm | null>(null);
  const [concept, setConcept] = useState<ConceptForm | null>(null);
  const [llm, setLlm] = useState<LlmForm | null>(null);
  const [reportAuto, setReportAuto] = useState<ReportAutoForm | null>(null);

  // 收益基准（API-163 搜索 / API-056 保存）：搜索只读本地目录，存在性与 L3 由后端判定。
  const [benchmarkQuery, setBenchmarkQuery] = useState("");
  const [benchmarkResults, setBenchmarkResults] = useState<BenchmarkOptionOut[] | null>(null);
  const [benchmarkCatalog, setBenchmarkCatalog] = useState<{
    status: string;
    degraded: boolean;
    asOf: string | null;
  } | null>(null);
  const [benchmarkSearching, setBenchmarkSearching] = useState(false);
  const [benchmarkSearchError, setBenchmarkSearchError] = useState<unknown>(null);
  const [benchmarkSaving, setBenchmarkSaving] = useState(false);
  const [benchmarkError, setBenchmarkError] = useState<unknown>(null);
  const [benchmarkConfirm, setBenchmarkConfirm] = useState<
    { kind: "option"; option: BenchmarkOptionOut } | { kind: "default" } | null
  >(null);

  // API-097：按生效阈值重建账单旗标（P0「需重建」提示的真实入口）。
  const [rebuildJobId, setRebuildJobId] = useState<string | null>(null);
  const [rebuildProgress, setRebuildProgress] = useState(0);
  const [rebuildError, setRebuildError] = useState<unknown>(null);
  const [rebuildDone, setRebuildDone] = useState(false);

  const [catalog, setCatalog] = useState<SectorCatalogItem[]>([]);
  const [catalogCursor, setCatalogCursor] = useState<string | null>(null);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [catalogError, setCatalogError] = useState<unknown>(null);
  const [conceptQuery, setConceptQuery] = useState("");

  // API-110：重置账单数据（不可撤销，需输入确认词）。
  const [resetOpen, setResetOpen] = useState(false);
  const [resetConfirm, setResetConfirm] = useState("");
  const [resetBusy, setResetBusy] = useState(false);
  const [resetResult, setResetResult] = useState<BillDataResetOut | null>(null);
  const [resetError, setResetError] = useState<unknown>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const list = await api.tokens.list();
      setTokens(list.items);
    } catch (err) {
      setError(err);
    }
  }, []);

  const hydrate = useCallback((next: SettingsOut) => {
    setSettings(next);
    setBill(billFormOf(next));
    setSessions(sessionsFormOf(next));
    setConcept(conceptFormOf(next));
    setLlm(llmFormOf(next));
    setReportAuto(reportAutoFormOf(next));
  }, []);

  const loadSettings = useCallback(async () => {
    if (!isAuthenticated()) {
      setSettingsLoading(false);
      return;
    }
    setSettingsLoading(true);
    setSettingsError(null);
    try {
      const next = await fetchSettings(true);
      if (!next) return;
      hydrate(next);
      // 服务端已保存过外观 → 覆盖本地（无行时由 AppShell 用本地值播种）。
      if (next.updated_at !== null) {
        setPreferences(updatePreferences(next.appearance));
      }
    } catch (err) {
      setSettingsError(err);
    } finally {
      setSettingsLoading(false);
    }
  }, [hydrate]);

  const loadProfile = useCallback(async () => {
    if (!isAuthenticated()) {
      setProfileLoading(false);
      return;
    }
    setProfileLoading(true);
    setProfileError(null);
    try {
      const me = await api.auth.me();
      setProfile(me.user);
      setNickname(me.user.display_name ?? "");
    } catch (err) {
      setProfileError(err);
    } finally {
      setProfileLoading(false);
    }
  }, []);

  async function saveNickname(event: FormEvent): Promise<void> {
    event.preventDefault();
    if (!profile) return;
    const next = nickname.trim();
    if (next === (profile.display_name ?? "")) return;
    setNicknameSaving(true);
    setNicknameError(null);
    try {
      const updated = await api.auth.updateMe({ display_name: next || null });
      setProfile(updated);
      setNickname(updated.display_name ?? "");
      toast.success("昵称已保存。");
    } catch (err) {
      setNicknameError(err);
      toast.error(toProblem(err).user_message);
    } finally {
      setNicknameSaving(false);
    }
  }

  async function logout(): Promise<void> {
    // 先让后端撤销 refresh 并清 HttpOnly cookie，失败也继续清本地内存态。
    try {
      await api.auth.logout();
    } catch {
      /* 网络异常不阻断登出 */
    }
    clearSession();
    clearSettingsCache();
    window.location.replace("/login");
  }

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    void loadProfile();
  }, [loadProfile]);

  useEffect(() => {
    void loadSettings();
  }, [loadSettings]);

  // API-097 重算任务：轮询到终态；成功后刷新设置（指纹/is_default）并提示完成。
  useEffect(() => {
    if (!rebuildJobId) return;
    const jobId = rebuildJobId;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    async function poll(): Promise<void> {
      try {
        const job: Job = await api.jobs.get(jobId);
        if (cancelled) return;
        setRebuildProgress(job.progress);
        if (job.status === "succeeded") {
          setRebuildJobId(null);
          setRebuildDone(true);
          await loadSettings();
          return;
        }
        if (job.status === "failed" || job.status === "cancelled") {
          setRebuildJobId(null);
          setRebuildError(job.error ?? new Error(`账单旗标重建未成功（${job.status}）。`));
          return;
        }
      } catch (err) {
        if (!cancelled) setRebuildError(err);
      }
      if (!cancelled) timer = setTimeout(() => void poll(), 800);
    }

    void poll();
    return () => {
      cancelled = true;
      if (timer !== null) clearTimeout(timer);
    };
  }, [rebuildJobId, loadSettings]);

  const loadCatalog = useCallback(async (cursor?: string) => {
    setCatalogLoading(true);
    try {
      const page = await api.sectors.list({
        taxonomy: "concept",
        active_only: true,
        limit: 100,
        cursor,
      });
      setCatalog((prev) => (cursor ? [...prev, ...page.items] : page.items));
      setCatalogCursor(page.has_more ? (page.next_cursor ?? null) : null);
      setCatalogError(null);
    } catch (err) {
      setCatalogError(err);
    } finally {
      setCatalogLoading(false);
    }
  }, []);

  useEffect(() => {
    if (settings && catalog.length === 0 && !catalogLoading && !catalogError) {
      void loadCatalog();
    }
  }, [settings, catalog.length, catalogLoading, catalogError, loadCatalog]);

  // 基准搜索：300ms 去抖；空串清空结果（后端空 q 不搜索）。
  const benchmarkWindow = settings?.benchmark.window ?? 200;
  useEffect(() => {
    const q = benchmarkQuery.trim();
    if (q.length === 0) {
      setBenchmarkResults(null);
      setBenchmarkCatalog(null);
      setBenchmarkSearchError(null);
      setBenchmarkSearching(false);
      return;
    }
    let cancelled = false;
    const timer = setTimeout(() => {
      setBenchmarkSearching(true);
      api.benchmarks
        .search({ q, window: benchmarkWindow })
        .then((result) => {
          if (cancelled) return;
          setBenchmarkResults(result.items ?? []);
          setBenchmarkCatalog({
            status: result.status,
            degraded: result.degraded,
            asOf: result.catalog_as_of ?? null,
          });
          setBenchmarkSearchError(null);
        })
        .catch((err: unknown) => {
          if (cancelled) return;
          setBenchmarkSearchError(err);
        })
        .finally(() => {
          if (!cancelled) setBenchmarkSearching(false);
        });
    }, 300);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [benchmarkQuery, benchmarkWindow]);

  async function applyBenchmark(instrumentId: string | null): Promise<void> {
    if (!settings) return;
    setBenchmarkSaving(true);
    setBenchmarkError(null);
    try {
      const { settings: next } = await api.settings.putBenchmark(
        { benchmark_id: instrumentId, window: settings.benchmark.window },
        { version: settings.version, idempotencyKey: newIdempotencyKey() },
      );
      cacheSettings(next);
      // 只更新基准与版本，保留其它分组未保存的编辑。
      setSettings(next);
      setBenchmarkConfirm(null);
      setBenchmarkQuery("");
      setBenchmarkResults(null);
      toast.success("基准已保存；指标、归因与净值回显会按新基准重算。");
      for (const key of ["assets", "metrics", "attribution", "nav", "dashboard"]) {
        void queryClient.invalidateQueries({ queryKey: [key] });
      }
    } catch (err) {
      setBenchmarkError(err);
      toast.error(toProblem(err).user_message);
      if (isApiProblemError(err) && err.status === 409) {
        // 版本冲突：刷新到最新版本，不静默覆盖。
        await loadSettings();
      }
    } finally {
      setBenchmarkSaving(false);
    }
  }

  function patchLocalPreferences(patch: Partial<Preferences>): void {
    const next = updatePreferences(patch);
    setPreferences(next);
    if (!settings) return;
    const appearance: NonNullable<SettingsPatchIn["appearance"]> = {};
    if (patch.theme !== undefined) appearance.theme = patch.theme;
    if (patch.density !== undefined) appearance.density = patch.density;
    if (patch.trend !== undefined) appearance.trend = patch.trend;
    if (Object.keys(appearance).length === 0) return;
    // 本地已生效；同步失败不回滚，也不阻断当前操作。
    void saveSettings({ appearance })
      .then((saved) => {
        if (saved) setSettings(saved);
      })
      .catch((err: unknown) => toast.error(toProblem(err).user_message));
  }

  async function submitGroup<T extends SettingsPatchIn>(
    group: string,
    patch: T | null,
  ): Promise<SettingsOut | null> {
    if (!patch) return null;
    setSaving(group);
    setSaveError(null);
    try {
      const next = await saveSettings(patch);
      if (next) {
        setSettings(next);
        if (group === "bill") setBill(billFormOf(next));
        if (group === "sessions") setSessions(sessionsFormOf(next));
        if (group === "concept") setConcept(conceptFormOf(next));
        if (group === "llm") setLlm(llmFormOf(next));
        if (group === "report_auto") setReportAuto(reportAutoFormOf(next));
        toast.success(`${GROUP_LABELS[group] ?? "设置"}已保存。`);
      }
      return next;
    } catch (err) {
      setSaveError(err);
      toast.error(toProblem(err).user_message);
      return null;
    } finally {
      setSaving(null);
    }
  }

  function billPatchOf(form: BillForm, base: BillForm): NonNullable<SettingsPatchIn["bill_flags"]> {
    const patch: NonNullable<SettingsPatchIn["bill_flags"]> = {};
    for (const field of BILL_FIELDS) {
      if (form[field.form] !== base[field.form]) {
        patch[field.api] = form[field.form];
      }
    }
    if (form.window !== base.window) patch.window_trading_days = form.window;
    return patch;
  }

  async function saveBill(): Promise<void> {
    if (!settings || !bill) return;
    const patch = billPatchOf(bill, billFormOf(settings));
    if (Object.keys(patch).length === 0) return;
    await submitGroup("bill", { bill_flags: patch });
  }

  async function resetBill(): Promise<void> {
    // 用 `null` 让后端恢复默认值，前端不重复维护默认口径。
    await submitGroup("bill", {
      bill_flags: {
        near_equal_tolerance_pct: null,
        chase_margin_pct: null,
        stop_loss_margin_pct: null,
        short_term_margin_pct: null,
        window_trading_days: null,
      },
    });
  }

  async function startRebuild(): Promise<void> {
    setRebuildError(null);
    setRebuildDone(false);
    setRebuildProgress(0);
    try {
      // scope=all + mode=full：按首末交易月逐月覆盖重建（后端截断最近 120 个月）。
      const accepted = await api.settings.rebuildTradeFlags(
        { scope: "all", mode: "full" },
        newIdempotencyKey(),
      );
      setRebuildJobId(accepted.job_id);
      toast.info("已开始重建账单旗标。");
    } catch (err) {
      setRebuildError(err);
      toast.error(toProblem(err).user_message);
    }
  }

  async function resetBillData(): Promise<void> {
    setResetBusy(true);
    setResetError(null);
    try {
      const result = await api.settings.resetBillData(newIdempotencyKey());
      setResetResult(result);
      setResetOpen(false);
      setResetConfirm("");
      toast.warning("账单数据已重置。");
      await loadSettings();
    } catch (err) {
      setResetError(err);
      toast.error(toProblem(err).user_message);
    } finally {
      setResetBusy(false);
    }
  }

  async function saveSessions(): Promise<void> {
    if (!settings || !sessions) return;
    const base = sessionsFormOf(settings);
    const patch: NonNullable<SettingsPatchIn["market_sessions"]> = {};
    const rowsChanged =
      sessions.rows.length !== base.rows.length ||
      sessions.rows.some(
        (row, index) => row.open !== base.rows[index]?.open || row.close !== base.rows[index]?.close,
      );
    if (rowsChanged) patch.sessions = sessions.rows;
    if (sessions.dataReadyAfter !== base.dataReadyAfter) {
      patch.data_ready_after = sessions.dataReadyAfter;
    }
    if (sessions.noticeEnabled !== base.noticeEnabled) {
      patch.session_notice_enabled = sessions.noticeEnabled;
    }
    if (Object.keys(patch).length === 0) return;
    await submitGroup("sessions", { market_sessions: patch });
  }

  async function saveConcept(): Promise<void> {
    if (!settings || !concept) return;
    const base = conceptFormOf(settings);
    const patch: NonNullable<SettingsPatchIn["concept_filters"]> = {};
    if (concept.mode !== base.mode) patch.mode = concept.mode;
    if (!sameCodes(concept.excluded, base.excluded)) {
      // 数组字段发全量（不做增量 diff）。
      patch.excluded = concept.excluded.map((item) => ({ code: item.code, name: item.name }));
    }
    if (Object.keys(patch).length === 0) return;
    await submitGroup("concept", { concept_filters: patch });
  }

  function toggleConcept(item: SectorCatalogItem): void {
    if (!concept) return;
    const exists = concept.excluded.some((entry) => entry.code === item.sector_code);
    setConcept({
      ...concept,
      excluded: exists
        ? concept.excluded.filter((entry) => entry.code !== item.sector_code)
        : [...concept.excluded, { code: item.sector_code, name: item.sector_name, resolved: true }],
    });
  }

  function changeLlmProvider(value: string): void {
    if (!llm) return;
    if (!value) {
      setLlm({ provider: "", model: "" });
      return;
    }
    const models = (settings?.llm.providers ?? []).find((item) => item.id === value)?.models ?? [];
    setLlm({
      provider: value,
      model: models.includes(llm.model) ? llm.model : (models[0] ?? ""),
    });
  }

  async function saveLlm(): Promise<void> {
    if (!settings || !llm) return;
    // 空选择 = 回到部署默认（RFC 7396 删键）；选择值成对提交。
    const patch: SettingsPatchIn = llm.provider
      ? { llm: { provider: llm.provider, model: llm.model } }
      : { llm: { provider: null, model: null } };
    await submitGroup("llm", patch);
  }

  async function saveReportAuto(): Promise<void> {
    if (!reportAuto) return;
    await submitGroup("report_auto", {
      report_auto: {
        monthly_enabled: reportAuto.monthly_enabled,
        annual_enabled: reportAuto.annual_enabled,
      },
    });
  }

  async function create(event: FormEvent): Promise<void> {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setCreated(null);
    const scopes: Array<"read" | "write"> = [];
    if (read) scopes.push("read");
    if (write) scopes.push("write");
    try {
      // 明文只返回一次：必须在此处立刻展示并提示
      setCreated(await api.tokens.create({ name, scopes }));
      setName("");
      await load();
    } catch (err) {
      setError(err);
    } finally {
      setBusy(false);
    }
  }

  async function revoke(token: PatToken): Promise<void> {
    if (!window.confirm(`撤销 PAT「${token.name}」？`)) return;
    setError(null);
    try {
      await api.tokens.revoke(token.token_id);
      await load();
    } catch (err) {
      setError(err);
    }
  }

  const tokenColumns: Array<DataTableColumn<PatToken>> = [
    { key: "name", header: "名称", priority: 1, render: (row) => row.name },
    { key: "prefix", header: "前缀", priority: 2, render: (row) => <code>{row.prefix}</code> },
    { key: "scopes", header: "权限", priority: 1, render: (row) => row.scopes.join(", ") },
    {
      key: "expires",
      header: "过期",
      priority: 3,
      render: (row) => (row.expires_at ? row.expires_at.slice(0, 10) : "—"),
    },
    {
      key: "actions",
      header: "操作",
      priority: 1,
      align: "right",
      render: (row) => (
        <button type="button" className="settings-btn settings-btn-ghost" onClick={() => void revoke(row)}>
          撤销
        </button>
      ),
    },
  ];

  const billInvalid = bill
    ? BILL_FIELDS.some((field) => !BILL_PATTERN.test(bill[field.form]))
    : false;
  const billDirty = Boolean(bill && settings && Object.keys(billPatchOf(bill, billFormOf(settings))).length > 0);
  const rebuildBusy = rebuildJobId !== null;
  const rebuildBlocked = billDirty || billInvalid;
  const windowOptions = bill && !WINDOW_OPTIONS.includes(bill.window)
    ? [bill.window, ...WINDOW_OPTIONS]
    : WINDOW_OPTIONS;
  const sessionsValidation = sessions ? validateSessions(sessions) : null;
  const sessionsDirty = Boolean(
    sessions &&
      settings &&
      (sessionsValidation === null
        ? JSON.stringify(sessions) !== JSON.stringify(sessionsFormOf(settings))
        : false),
  );
  const conceptDirty = Boolean(
    concept &&
      settings &&
      (concept.mode !== conceptFormOf(settings).mode ||
        !sameCodes(concept.excluded, conceptFormOf(settings).excluded)),
  );

  const catalogOptions = useMemo(() => {
    const query = conceptQuery.trim().toLowerCase();
    if (!query) return catalog;
    return catalog.filter(
      (item) =>
        item.sector_name.toLowerCase().includes(query) ||
        item.sector_code.toLowerCase().includes(query),
    );
  }, [catalog, conceptQuery]);

  const selectedCodes = useMemo(
    () => new Set((concept?.excluded ?? []).map((item) => item.code)),
    [concept],
  );

  const saveErrorMessage = saveError ? toProblem(saveError).user_message : null;

  const llmProviders = settings?.llm.providers ?? [];
  const llmSelectedModels =
    llm && llm.provider
      ? llmProviders.find((item) => item.id === llm.provider)?.models ?? []
      : [];
  const llmDefaultProviderName =
    llmProviders.find((item) => item.id === settings?.llm.default_provider)?.name ??
    settings?.llm.default_provider ??
    "";
  const llmDirty =
    settings && llm
      ? llm.provider !== (settings.llm.provider ?? "") || llm.model !== (settings.llm.model ?? "")
      : false;
  const reportAutoDirty =
    settings && reportAuto
      ? reportAuto.monthly_enabled !== settings.report_auto.monthly_enabled ||
        reportAuto.annual_enabled !== settings.report_auto.annual_enabled
      : false;

  return (
    <div className="settings">
      <header className="settings-head">
        <div className="settings-eyebrow">Preferences</div>
        <h1 className="settings-title">设置</h1>
        <p className="settings-sub">
          个人信息、外观、账单旗标阈值、行情时段、概念过滤与助手模型；偏好同步到当前账号。
        </p>
      </header>

      {profile || profileLoading || profileError ? (
        <section className="settings-card settings-profile">
          <div className="settings-card-head">
            <h2>个人信息</h2>
            <span className="settings-meta">账号资料 · 昵称保存到云端</span>
            <div className="settings-actions settings-profile-actions">
              <button
                type="button"
                className="settings-btn settings-btn-danger"
                onClick={() => void logout()}
              >
                退出登录
              </button>
            </div>
          </div>

          {profileLoading && !profile ? <p className="settings-hint">正在加载个人信息…</p> : null}
          {profileError ? (
            <ProblemView error={profileError} onRetry={() => void loadProfile()} />
          ) : null}

          {profile ? (
            <>
              <div className="settings-profile-grid">
                <div className="settings-profile-item">
                  <span className="settings-label">邮箱</span>
                  <span className="settings-profile-value">{profile.email}</span>
                </div>
                <div className="settings-profile-item">
                  <span className="settings-label">上次登录时间</span>
                  <span className="settings-profile-value">
                    {profile.last_login_at ? formatChatDateTime(profile.last_login_at) : "—"}
                  </span>
                </div>
              </div>

              <form className="settings-profile-form" onSubmit={(event) => void saveNickname(event)}>
                <label className="settings-field">
                  昵称
                  <input
                    value={nickname}
                    maxLength={40}
                    placeholder="设置一个昵称"
                    onChange={(event) => setNickname(event.target.value)}
                  />
                </label>
                <button
                  type="submit"
                  className="settings-btn"
                  disabled={nicknameSaving || nickname.trim() === (profile.display_name ?? "")}
                >
                  {nicknameSaving ? "保存中…" : "保存昵称"}
                </button>
              </form>
              {nicknameError ? (
                <p className="settings-error" role="alert">
                  保存失败：{toProblem(nicknameError).user_message}
                </p>
              ) : null}
            </>
          ) : null}
        </section>
      ) : null}

      <ProblemView error={error} onRetry={() => void load()} />

      <section className="settings-card">
        <div className="settings-card-head">
          <h2>外观与显示</h2>
          <span className="settings-meta">
            {isAuthenticated() ? "立即生效 · 已同步到云端" : "立即生效 · 存于浏览器"}
          </span>
        </div>

        <div className="settings-row">
          <div>
            <div className="settings-label">表格密度</div>
            <div className="settings-hint">影响 DataTable 行高与内边距，不影响字号层级。</div>
          </div>
          <div className="settings-seg" role="group" aria-label="表格密度">
            {DENSITY_OPTIONS.map((option) => (
              <button
                key={option.value}
                type="button"
                className={preferences.density === option.value ? "is-active" : ""}
                aria-pressed={preferences.density === option.value}
                title={option.hint}
                onClick={() => patchLocalPreferences({ density: option.value })}
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>

        <div className="settings-row">
          <div>
            <div className="settings-label">涨跌色</div>
            <div className="settings-hint">
              颜色只作辅助，正负号与箭头仍由后端字符串与文案表达（WCAG 2.2 1.4.1）。
            </div>
          </div>
          <div className="settings-seg" role="group" aria-label="涨跌色">
            {TREND_OPTIONS.map((option) => (
              <button
                key={option.value}
                type="button"
                className={preferences.trend === option.value ? "is-active" : ""}
                aria-pressed={preferences.trend === option.value}
                title={option.hint}
                onClick={() => patchLocalPreferences({ trend: option.value })}
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>

        <div className="settings-row">
          <div>
            <div className="settings-label">主题</div>
            <div className="settings-hint">深色主题使用同名 token 覆盖；跟随系统时由系统偏好解析，切换后立即生效。</div>
          </div>
          <div className="settings-seg" role="group" aria-label="主题">
            {THEME_OPTIONS.map((option) => (
              <button
                key={option.value}
                type="button"
                className={preferences.theme === option.value ? "is-active" : ""}
                aria-pressed={preferences.theme === option.value}
                title={option.hint}
                onClick={() => patchLocalPreferences({ theme: option.value })}
              >
                {option.label}
              </button>
            ))}
          </div>
        </div>
      </section>

      {settingsError ? <ProblemView error={settingsError} onRetry={() => void loadSettings()} /> : null}
      {settingsLoading && !settings ? (
        <section className="settings-card">
          <p className="settings-hint">正在加载云端配置…</p>
        </section>
      ) : null}

      {saveErrorMessage ? (
        <p className="settings-error" role="alert">
          保存失败：{saveErrorMessage}
        </p>
      ) : null}

      {settings && bill ? (
        <section className="settings-card">
          <div className="settings-card-head">
            <h2>账单旗标阈值</h2>
            <span className="settings-meta">
              {settings.bill_flags.is_default
                ? "当前为默认阈值"
                : `配置指纹 ${settings.bill_flags.flags_hash}`}
            </span>
          </div>

          {!settings.bill_flags.is_default ? (
            <div className="settings-notice" role="status">
              <strong>需重建账单旗标</strong>
              <p className="settings-hint">
                阈值或窗口与默认值不同：看板与回合洞察中已有旗标仍按旧配置生成，点击下方「立即重算」后才会按新配置更新。
              </p>
            </div>
          ) : null}
          <div className="settings-form-grid">
            {BILL_FIELDS.map((field) => (
              <div className="settings-field-group" key={field.form}>
                <label className="settings-field">
                  {field.label}
                  <input
                    value={bill[field.form]}
                    inputMode="decimal"
                    aria-invalid={!BILL_PATTERN.test(bill[field.form])}
                    onChange={(event) => setBill({ ...bill, [field.form]: event.target.value })}
                  />
                </label>
                <span className="settings-hint">{field.hint}</span>
              </div>
            ))}
            <div className="settings-field-group">
              <label className="settings-field">
                取窗交易日数
                <select
                  value={bill.window}
                  onChange={(event) => setBill({ ...bill, window: event.target.value })}
                >
                  {windowOptions.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
              </label>
              <span className="settings-hint">价格类旗标取前后各 N 个行情日（不含当日）。</span>
            </div>
          </div>

          {billInvalid ? (
            <p className="settings-hint">阈值格式应为「1.00%」（两位小数）；具体范围由后端校验。</p>
          ) : null}
          <div className="settings-actions">
            <button
              type="button"
              className="settings-btn"
              disabled={!billDirty || billInvalid || saving !== null}
              onClick={() => void saveBill()}
            >
              {saving === "bill" ? "保存中…" : "保存阈值"}
            </button>
            <button
              type="button"
              className="settings-btn settings-btn-ghost"
              disabled={saving !== null}
              onClick={() => void resetBill()}
            >
              恢复默认
            </button>
            <button
              type="button"
              className="settings-btn settings-btn-ghost"
              data-testid="settings-rebuild"
              disabled={saving !== null || rebuildBusy || rebuildBlocked}
              onClick={() => void startRebuild()}
            >
              {rebuildBusy ? `重算中 ${rebuildProgress}%…` : "立即重算"}
            </button>
          </div>
          {rebuildBlocked && !rebuildBusy ? (
            <p className="settings-hint">先保存或修正阈值，再按当前配置重建账单旗标。</p>
          ) : null}
          {rebuildDone ? (
            <p className="settings-hint" data-testid="settings-rebuild-done">
              已按当前生效阈值重建账单旗标。
            </p>
          ) : null}
          {rebuildError ? (
            <p className="settings-error" role="alert">
              重建失败：{toProblem(rebuildError).user_message}
            </p>
          ) : null}
        </section>
      ) : null}

      {settings && sessions ? (
        <section className="settings-card">
          <div className="settings-card-head">
            <h2>行情时段与基准</h2>
            <span className="settings-meta">{settings.market_sessions.timezone}</span>
          </div>
          <p className="settings-hint">
            仅影响盘前/盘后提示文案，不改变系统收盘口径与资产估值边界。
          </p>

          <div className="settings-stack">
            {sessions.rows.map((row, index) => (
              <div className="settings-session-row" key={index}>
                <label className="settings-field">
                  第 {index + 1} 段开盘
                  <input
                    type="time"
                    value={row.open}
                    onChange={(event) =>
                      setSessions({
                        ...sessions,
                        rows: sessions.rows.map((item, i) =>
                          i === index ? { ...item, open: event.target.value } : item,
                        ),
                      })
                    }
                  />
                </label>
                <label className="settings-field">
                  收盘
                  <input
                    type="time"
                    value={row.close}
                    onChange={(event) =>
                      setSessions({
                        ...sessions,
                        rows: sessions.rows.map((item, i) =>
                          i === index ? { ...item, close: event.target.value } : item,
                        ),
                      })
                    }
                  />
                </label>
                <button
                  type="button"
                  className="settings-btn settings-btn-ghost"
                  disabled={sessions.rows.length <= 1}
                  onClick={() =>
                    setSessions({
                      ...sessions,
                      rows: sessions.rows.filter((_, i) => i !== index),
                    })
                  }
                >
                  删除
                </button>
              </div>
            ))}
          </div>

          {sessions.rows.length < 2 && (
            <div className="settings-actions">
              <button
                type="button"
                className="settings-btn settings-btn-ghost"
                onClick={() =>
                  setSessions({
                    ...sessions,
                    rows: [...sessions.rows, { open: '', close: '' }],
                  })
                }
              >
                增加时段
              </button>
            </div>
          )}

          <div className="settings-field-group">
            <label className="settings-field">
              盘后就绪时间
              <input
                type="time"
                value={sessions.dataReadyAfter}
                disabled={true}
                onChange={(event) =>
                  setSessions({ ...sessions, dataReadyAfter: event.target.value })
                }
              />
            </label>
            <span className="settings-hint">不早于最后一段收盘时间。（系统管理员设定，暂不支持调整）</span>
          </div>

          <label className="check settings-check">
            <input
              type="checkbox"
              checked={sessions.noticeEnabled}
              onChange={(event) =>
                setSessions({ ...sessions, noticeEnabled: event.target.checked })
              }
            />
            显示行情时段提示
          </label>

          {sessionsValidation ? <p className="settings-hint">{sessionsValidation}</p> : null}
          <div className="settings-actions">
            <button
              type="button"
              className="settings-btn"
              disabled={!sessionsDirty || saving !== null}
              onClick={() => void saveSessions()}
            >
              {saving === "sessions" ? "保存中…" : "保存时段"}
            </button>
            <button
              type="button"
              className="settings-btn settings-btn-ghost"
              disabled={saving !== null}
              onClick={() => void submitGroup("sessions", { market_sessions: null })}
            >
              恢复默认
            </button>
          </div>

          <div className="settings-benchmark" data-testid="settings-benchmark">
            <div className="settings-card-head">
              <h3>收益基准</h3>
              <span className="settings-meta">
                {settings.benchmark.source === "default" ? "系统默认" : "我的设置"}
              </span>
            </div>
            <p className="settings-hint">
              影响看板三线、指标、归因、净值回显、回合洞察与报告；不影响板块权重基准与交易日历。
            </p>

            <div className="settings-benchmark-current">
              <div className="settings-benchmark-title">
                <strong>{settings.benchmark.display_name ?? settings.benchmark.benchmark_id}</strong>
                <span className="settings-benchmark-tag">
                  {benchmarkKindLabel(settings.benchmark.kind)}
                </span>
                <span className="settings-benchmark-tag">
                  {benchmarkBasisLabel(settings.benchmark.return_basis)}
                </span>
                <span
                  className={`settings-benchmark-status is-${settings.benchmark.status}`}
                  data-testid="settings-benchmark-status"
                >
                  {benchmarkStatusLabel(settings.benchmark.status)}
                </span>
              </div>
              <div className="settings-benchmark-meta">
                <span>代码 {settings.benchmark.benchmark_id}</span>
                <span>覆盖 {coverageText(settings.benchmark.coverage_pct)}</span>
                <span>窗口 {settings.benchmark.window} 点</span>
                <span>行情截至 {settings.benchmark.last_available_date ?? "—"}</span>
              </div>
              {settings.benchmark.unavailable_reason ? (
                <p className="settings-hint" data-testid="settings-benchmark-reason">
                  不可用原因：{benchmarkStatusLabel(settings.benchmark.status)}
                  （{settings.benchmark.unavailable_reason}）
                </p>
              ) : null}
              {settings.benchmark.return_basis === "price" ||
              settings.benchmark.return_basis === "price_proxy" ? (
                <p className="settings-hint">
                  基准为价格序列，不含分红，长期会系统性低估收益。
                </p>
              ) : null}
            </div>

            <div className="settings-benchmark-search">
              <label className="settings-field">
                搜索指数 / ETF / 个股
                <input
                  value={benchmarkQuery}
                  onChange={(event) => setBenchmarkQuery(event.target.value)}
                  placeholder="输入中文名称或代码，如 沪深300 / 510300 / 贵州茅台"
                  autoComplete="off"
                  aria-label="搜索基准标的"
                />
              </label>
              {benchmarkSearching ? <span className="settings-hint">搜索中…</span> : null}
            </div>

            {benchmarkSearchError ? (
              <p className="settings-error" role="alert">
                搜索失败：{toProblem(benchmarkSearchError).user_message}
              </p>
            ) : null}

            {benchmarkCatalog && benchmarkCatalog.degraded ? (
              <p className="settings-hint" data-testid="settings-benchmark-catalog">
                证券目录状态：{benchmarkStatusLabel(benchmarkCatalog.status)}
                {benchmarkCatalog.asOf ? `（目录截至 ${benchmarkCatalog.asOf}）` : ""}
                ；目录未同步时无法搜索新标的，但已设置基准仍会回显。
              </p>
            ) : null}

            {benchmarkQuery.trim().length > 0 && benchmarkResults != null ? (
              benchmarkResults.length === 0 ? (
                <p className="settings-hint" data-testid="settings-benchmark-empty">
                  未找到匹配的指数/ETF/股票，无法作为基准。
                </p>
              ) : (
                <ul className="settings-benchmark-results" data-testid="settings-benchmark-results">
                  {benchmarkResults.map((option) => {
                    const parts = splitInstrumentId(option.instrument_id);
                    const selectable = option.status === "ok";
                    return (
                      <li key={option.instrument_id}>
                        <div className="settings-benchmark-option">
                          {parts.prefix ? (
                            <span className="settings-benchmark-prefix">{parts.prefix}:</span>
                          ) : null}
                          <span className="settings-benchmark-name">{option.display_name}</span>
                          <span className="settings-benchmark-code">{parts.code}</span>
                          <span className="settings-benchmark-tag">{benchmarkKindLabel(option.kind)}</span>
                          <span className="settings-benchmark-tag">
                            {benchmarkBasisLabel(option.return_basis)}
                          </span>
                          <span className={`settings-benchmark-status is-${option.status}`}>
                            {option.status === "ok"
                              ? "可设为基准"
                              : benchmarkStatusLabel(option.status)}
                          </span>
                          <span className="settings-benchmark-coverage">
                            覆盖 {coverageText(option.coverage_pct)}
                          </span>
                          <button
                            type="button"
                            className="settings-btn settings-btn-ghost"
                            disabled={!selectable || benchmarkSaving}
                            title={
                              selectable
                                ? "设为我的基准"
                                : "该标的暂无可用行情或已退市，不能设为基准"
                            }
                            onClick={() => setBenchmarkConfirm({ kind: "option", option })}
                          >
                            设为基准
                          </button>
                        </div>
                      </li>
                    );
                  })}
                </ul>
              )
            ) : null}

            {benchmarkConfirm ? (
              <div className="settings-benchmark-confirm" role="group" aria-label="确认基准变更">
                <p>
                  {benchmarkConfirm.kind === "default"
                    ? "恢复为系统默认基准？"
                    : `将基准设为「${benchmarkConfirm.option.display_name}」（${
                        benchmarkConfirm.option.instrument_id
                      }）？`}
                  历史指标会按新基准重算；已生成的报告不追溯。
                </p>
                <div className="settings-actions">
                  <button
                    type="button"
                    className="settings-btn"
                    data-testid="settings-benchmark-confirm"
                    disabled={benchmarkSaving}
                    onClick={() =>
                      void applyBenchmark(
                        benchmarkConfirm.kind === "default"
                          ? null
                          : benchmarkConfirm.option.instrument_id,
                      )
                    }
                  >
                    {benchmarkSaving ? "保存中…" : "确认保存"}
                  </button>
                  <button
                    type="button"
                    className="settings-btn settings-btn-ghost"
                    disabled={benchmarkSaving}
                    onClick={() => setBenchmarkConfirm(null)}
                  >
                    取消
                  </button>
                </div>
              </div>
            ) : null}

            {benchmarkError ? (
              <p className="settings-error" role="alert" data-testid="settings-benchmark-error">
                保存失败：{toProblem(benchmarkError).user_message}
                {isApiProblemError(benchmarkError) &&
                benchmarkError.problem.code === "VERSION_CONFLICT"
                  ? "（版本冲突，已刷新到最新设置，请重试）"
                  : ""}
              </p>
            ) : null}

            <div className="settings-actions">
              <button
                type="button"
                className="settings-btn settings-btn-ghost"
                data-testid="settings-benchmark-reset"
                disabled={benchmarkSaving}
                onClick={() => setBenchmarkConfirm({ kind: "default" })}
              >
                恢复系统默认
              </button>
              <span className="settings-hint">
                当前版本 v{settings.version}；保存使用 If-Match 乐观锁，冲突不会覆盖。
              </span>
            </div>
          </div>
        </section>
      ) : null}

      {settings && concept ? (
        <section className="settings-card">
          <div className="settings-card-head">
            <h2>概念板块过滤</h2>
            <span className="settings-meta">仅影响概念轴，行业轴不变</span>
          </div>

          <div className="settings-field-group">
            <label className="settings-field">
              模式
              <select
                value={concept.mode}
                onChange={(event) =>
                  setConcept({ ...concept, mode: event.target.value as ConceptForm["mode"] })
                }
              >
                {CONCEPT_MODES.map((option) => (
                  <option key={option.value} value={option.value} title={option.hint}>
                    {option.label}
                  </option>
                ))}
              </select>
            </label>
            <span className="settings-hint">
              {CONCEPT_MODES.find((option) => option.value === concept.mode)?.hint}
            </span>
          </div>

          <div className="settings-label">已排除概念（{concept.excluded.length}）</div>
          {concept.excluded.length === 0 ? (
            <p className="settings-hint">尚未排除任何概念。</p>
          ) : (
            <ul className="settings-chips">
              {concept.excluded.map((entry) => (
                <li key={entry.code} className={entry.resolved ? "" : "is-unresolved"}>
                  <span>{entry.name}</span>
                  <code>{entry.code}</code>
                  {entry.resolved ? null : <em>目录中未找到</em>}
                  <button
                    type="button"
                    aria-label={`移除 ${entry.name}`}
                    onClick={() =>
                      setConcept({
                        ...concept,
                        excluded: concept.excluded.filter((item) => item.code !== entry.code),
                      })
                    }
                  >
                    ×
                  </button>
                </li>
              ))}
            </ul>
          )}

          <div className="settings-row settings-catalog">
            <div>
              <div className="settings-label">概念目录</div>
              <div className="settings-hint">
                默认只列启用中的概念（API-088）。目录未同步时为空，可稍后在概念页同步。
              </div>
            </div>
            <input
              className="settings-search"
              type="search"
              placeholder="按名称或代码筛选"
              value={conceptQuery}
              onChange={(event) => setConceptQuery(event.target.value)}
            />
          </div>

          <ProblemView error={catalogError} onRetry={() => void loadCatalog()} />

          {catalogOptions.length === 0 && !catalogLoading ? (
            <p className="settings-hint">没有可添加的概念。</p>
          ) : (
            <div className="settings-catalog-list">
              {catalogOptions.map((item) => (
                <label className="check" key={item.sector_code}>
                  <input
                    type="checkbox"
                    checked={selectedCodes.has(item.sector_code)}
                    onChange={() => toggleConcept(item)}
                  />
                  {item.sector_name}
                  <code>{item.sector_code}</code>
                </label>
              ))}
            </div>
          )}

          {catalogCursor ? (
            <div className="settings-actions">
              <button
                type="button"
                className="settings-btn settings-btn-ghost"
                disabled={catalogLoading}
                onClick={() => void loadCatalog(catalogCursor)}
              >
                {catalogLoading ? "加载中…" : "加载更多"}
              </button>
            </div>
          ) : null}

          <div className="settings-actions">
            <button
              type="button"
              className="settings-btn"
              disabled={!conceptDirty || saving !== null}
              onClick={() => void saveConcept()}
            >
              {saving === "concept" ? "保存中…" : "保存过滤"}
            </button>
            <button
              type="button"
              className="settings-btn settings-btn-ghost"
              disabled={saving !== null}
              onClick={() => void submitGroup("concept", { concept_filters: null })}
            >
              恢复默认
            </button>
          </div>
        </section>
      ) : null}

      {settings && llm ? (
        <section className="settings-card">
          <div className="settings-card-head">
            <h2>助手模型</h2>
            <span className="settings-meta">
              {settings.llm.enabled ? "保存后下一条消息即生效 · 已同步到云端" : "部署未启用 LLM"}
            </span>
          </div>
          <p className="settings-hint">
            星星助手使用的模型供应商与模型；可用目录由服务端配置（config/llm_providers.json），
            缺少 API key 的供应商不可选。选择跟随默认时，使用{" "}
            {llmDefaultProviderName} · {settings.llm.default_model}。
          </p>

          <div className="settings-field-group">
            <label className="settings-field">
              供应商
              <select
                value={llm.provider}
                onChange={(event) => changeLlmProvider(event.target.value)}
              >
                <option value="">跟随默认（{llmDefaultProviderName}）</option>
                {llmProviders.map((item) => (
                  <option key={item.id} value={item.id} disabled={!item.available}>
                    {item.name}
                    {item.available ? "" : "（缺少 API key）"}
                  </option>
                ))}
              </select>
            </label>

            <label className="settings-field">
              模型
              <select
                value={llm.model}
                disabled={llm.provider === ""}
                onChange={(event) => setLlm({ ...llm, model: event.target.value })}
              >
                {llm.provider === "" ? (
                  <option value="">{settings.llm.default_model}（默认）</option>
                ) : (
                  llmSelectedModels.map((model) => (
                    <option key={model} value={model}>
                      {model}
                    </option>
                  ))
                )}
              </select>
            </label>

            <span className="settings-hint">
              {llm.provider === ""
                ? "当前跟随部署默认，未做个人选择。"
                : `保存后使用 ${llm.provider} · ${llm.model}`}
            </span>
          </div>

          <div className="settings-actions">
            <button
              type="button"
              className="settings-btn"
              disabled={!llmDirty || saving !== null}
              onClick={() => void saveLlm()}
            >
              {saving === "llm" ? "保存中…" : "保存模型"}
            </button>
            <button
              type="button"
              className="settings-btn settings-btn-ghost"
              disabled={saving !== null}
              onClick={() => void submitGroup("llm", { llm: { provider: null, model: null } })}
            >
              恢复默认
            </button>
          </div>
        </section>
      ) : null}

      {settings && reportAuto ? (
        <section className="settings-card">
          <div className="settings-card-head">
            <h2>自动报告</h2>
            <span className="settings-meta">最后交易日 16:30 后自动生成 · 默认关闭</span>
          </div>
          <p className="settings-hint">
            开启后，系统在每月/每年最后一个交易日收盘后自动生成报告；行情数据延迟时在宽限期内重试，
            超过宽限期会记录一次「未生成」提示，不补跑。
          </p>
          <div className="settings-checks">
            <label className="check">
              <input
                type="checkbox"
                checked={reportAuto.monthly_enabled}
                onChange={(event) =>
                  setReportAuto({ ...reportAuto, monthly_enabled: event.target.checked })
                }
              />
              自动生成月报
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={reportAuto.annual_enabled}
                onChange={(event) =>
                  setReportAuto({ ...reportAuto, annual_enabled: event.target.checked })
                }
              />
              自动生成年报
            </label>
          </div>
          <div className="settings-actions">
            <button
              type="button"
              className="settings-btn"
              disabled={!reportAutoDirty || saving !== null}
              onClick={() => void saveReportAuto()}
            >
              {saving === "report_auto" ? "保存中…" : "保存自动报告"}
            </button>
            <button
              type="button"
              className="settings-btn settings-btn-ghost"
              disabled={saving !== null}
              onClick={() =>
                void submitGroup("report_auto", {
                  report_auto: { monthly_enabled: false, annual_enabled: false },
                })
              }
            >
              全部关闭
            </button>
          </div>
        </section>
      ) : null}

      <section className="settings-card">
        <div className="settings-card-head">
          <h2>创建 PAT</h2>
          <span className="settings-meta">read / write 至少选一项</span>
        </div>
        <form onSubmit={(event) => void create(event)}>
          <label className="settings-field">
            名称
            <input value={name} onChange={(e) => setName(e.target.value)} maxLength={64} required />
          </label>
          <div className="settings-checks">
            <label className="check">
              <input type="checkbox" checked={read} onChange={(e) => setRead(e.target.checked)} />
              read（只读）
            </label>
            <label className="check">
              <input type="checkbox" checked={write} onChange={(e) => setWrite(e.target.checked)} />
              write（可写）
            </label>
          </div>
          <button className="settings-btn" type="submit" disabled={busy || (!read && !write) || !name}>
            {busy ? "创建中…" : "创建"}
          </button>
        </form>
      </section>

      {created ? (
        <section className="settings-card settings-token-once">
          <div className="settings-card-head">
            <h2>请立即保存：只显示这一次</h2>
          </div>
          <code className="settings-token-value">{created.token}</code>
          <p className="settings-hint">离开本页后无法再次查看明文；若遗失请撤销后重新创建。</p>
        </section>
      ) : null}

      <section className="settings-card">
        <div className="settings-card-head">
          <h2>已创建</h2>
          <span className="settings-meta">{tokens.length} 个</span>
        </div>
        <DataTable
          caption="PAT 令牌列表"
          columns={tokenColumns}
          rows={tokens}
          rowKey={(row) => row.token_id}
          emptyText="暂无令牌"
        />
      </section>

      <section className="settings-card settings-card-danger">
        <div className="settings-card-head">
          <h2>重置账单数据</h2>
          <span className="settings-meta">不可撤销</span>
        </div>
        <p className="settings-hint">
          清空当前账号的账单、导入批次与模板、回合、净值、资产与指标数据；偏好设置与令牌不受影响，且无法恢复。
        </p>
        {resetOpen ? (
          <div>
            <label className="settings-field">
              输入「重置」确认
              <input
                value={resetConfirm}
                onChange={(event) => setResetConfirm(event.target.value)}
                placeholder="重置"
                autoComplete="off"
              />
            </label>
            <div className="settings-actions">
              <button
                type="button"
                className="settings-btn settings-btn-danger"
                data-testid="settings-reset-confirm"
                disabled={resetBusy || resetConfirm.trim() !== "重置"}
                onClick={() => void resetBillData()}
              >
                {resetBusy ? "重置中…" : "确认重置"}
              </button>
              <button
                type="button"
                className="settings-btn settings-btn-ghost"
                disabled={resetBusy}
                onClick={() => {
                  setResetOpen(false);
                  setResetConfirm("");
                }}
              >
                取消
              </button>
            </div>
          </div>
        ) : (
          <div className="settings-actions">
            <button
              type="button"
              className="settings-btn settings-btn-danger"
              data-testid="settings-reset"
              onClick={() => {
                setResetOpen(true);
                setResetResult(null);
                setResetError(null);
              }}
            >
              重置账单数据
            </button>
          </div>
        )}
        {resetResult ? (
          <p className="settings-hint" data-testid="settings-reset-done">
            已删除 {resetResult.total} 行账单数据。
          </p>
        ) : null}
        {resetError ? (
          <p className="settings-error" role="alert">
            重置失败：{toProblem(resetError).user_message}
          </p>
        ) : null}
      </section>
    </div>
  );
}
