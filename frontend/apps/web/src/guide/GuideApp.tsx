import { useEffect, useRef, useState, type ReactElement } from "react";
import { createPortal } from "react-dom";
import { api } from "../client";
import { saveTokens } from "../store/session";
import { useGuideAuth } from "./useGuideAuth";

/**
 * 一键体验账号（明文内置，仅供访客体验；该账号内勿存私密数据）：
 * 本地 dev 用 seed 账号（有演示数据），线上构建保持公开 demo 账号不变。
 */
const DEMO_ACCOUNT = import.meta.env.DEV
  ? { email: "1234@dev.com", password: "1234" }
  : { email: "xingst01@demo.com", password: "xingst666" };

/** 合规声明：全站统一口径，页脚与独立合规区块、FAQ 复用同一段文案。 */
const COMPLIANCE =
  "本系统仅为个人交易复盘工具，所展示的数据、指标与分析均基于您自行导入的历史账单计算，" +
  "不构成任何投资建议、投资咨询、收益承诺或证券买卖依据。历史业绩不代表未来表现，投资有风险，入市需谨慎。";

const FLOW = [
  { icon: "⇪", title: "导入账单", desc: "上传券商对账单，认列认类型", core: true },
  { icon: "⚙", title: "解析与对账", desc: "余额链核对，存疑行进隔离区", core: false },
  { icon: "▤", title: "资产与持仓", desc: "每日市值现金，自动对账平账", core: false },
  { icon: "↻", title: "回合", desc: "一只股票从买到卖的完整盈亏", core: false },
  { icon: "📈", title: "净值 · 指标 · 归因", desc: "收益率曲线 + 18 项行为指标", core: false },
];

const PROCESS = [
  { num: "01", title: "认列", desc: "识别每一列是什么：哪列是日期、哪列是金额。", code: "trade_date" },
  { num: "02", title: "认类型", desc: "每行「摘要」属于买入/卖出/分红/划转。", code: "summary→summary_code" },
  { num: "03", title: "对账", desc: "用「资金余额」把流水串成不断裂的链。", code: "上一行余额 ± 本行金额" },
  { num: "04", title: "落账·隔离", desc: "确认的行进账本，存疑的行进隔离区，绝不猜。", code: "ledger.trade" },
];

const MAPPING: Array<[string, string, string]> = [
  ["日期", "trade_date", "归一为日期类型"],
  ["证券代码", "security_code", "保留前导零（如 000651）"],
  ["摘要", "summary / summary_code", "摘要原文 + 归一编码（sys_buy_stock 等）"],
  ["买卖标志", "side", "含「证券买入」→ buy，「卖出」→ sell，否则 unknown"],
  ["成交数量", "quantity_units", "×10000 标度整数（200 股 → 20000）"],
  ["成交均价", "price_units", "×1000000 标度（37.05 → 37050000）"],
  ["发生金额", "amount_units", "带符号净额（买入为负，如 -741515）"],
  ["佣金+印花税+其他费", "commission_units / stamp_tax_other_fee_units", "三费归一，印花税与其他费合并"],
  ["资金余额", "cash_balance_units", "对账锚点"],
];

type Shot = { src: string; alt: string; width: number; height: number };

/** 看板界面截图：用于功能卡片的轮播展示。 */
const DASHBOARD_SHOTS: Shot[] = [
  { src: "/guide/dashboard-1.png", alt: "看板界面截图 1", width: 2758, height: 1518 },
  { src: "/guide/dashboard-2.png", alt: "看板界面截图 2", width: 2688, height: 1316 },
  { src: "/guide/dashboard-3.png", alt: "看板界面截图 3", width: 2602, height: 1178 },
  { src: "/guide/dashboard-4.png", alt: "看板界面截图 4", width: 2718, height: 1070 },
];

/** 买卖旗标：列表与旗标设置两张截图。 */
const FLAG_SHOTS: Shot[] = [
  { src: "/guide/trade-flag.png", alt: "买卖旗标界面截图", width: 2588, height: 956 },
  { src: "/guide/trade-flag-setting.png", alt: "买卖旗标设置界面截图", width: 1784, height: 916 },
];

const FEATURES: Array<{ icon: string; title: string; desc: string; shots: Shot[] }> = [
  { icon: "▤", title: "看板", desc: "总资产、收益、回撤一屏总览，数据就绪自动更新。", shots: DASHBOARD_SHOTS },
  { icon: "⚑", title: "买卖旗标", desc: "为买卖打上抄底、追涨、卖飞等自定义旗标，按交易行为归类分析。", shots: FLAG_SHOTS },
  {
    icon: "↻",
    title: "回合",
    desc: "一只股票从买到卖的完整盈亏，含执行价差洞察。",
    shots: [{ src: "/guide/round.png", alt: "回合分析界面截图", width: 2402, height: 1504 }],
  },
  {
    icon: "📈",
    title: "净值与指标",
    desc: "收益率曲线 + 18 项行为指标，看清自己的交易画像。",
    shots: [{ src: "/guide/pnl.png", alt: "净值与指标界面截图", width: 2424, height: 1452 }],
  },
  {
    icon: "◔",
    title: "归因",
    desc: "收益从哪来、风险敞口在哪，板块与选股拆解。",
    shots: [{ src: "/guide/attribution.png", alt: "收益归因界面截图", width: 2446, height: 1614 }],
  },
  {
    icon: "▦",
    title: "资产表",
    desc: "每日持仓市值与现金对账，异常状态一目了然。",
    shots: [{ src: "/guide/assets.png", alt: "资产表界面截图", width: 2748, height: 1296 }],
  },
];

const STEPS = [
  { title: "导出对账单", desc: "从券商 App 或 PC 端导出交割单 / 对账单，支持 xlsx、xls、csv。" },
  { title: "导入并确认", desc: "上传后系统自动认列认类型，核对预览无误，确认落账。" },
  { title: "查看复盘", desc: "资产、回合、净值自动生成，开始你的投资复盘。" },
];

/** 月报/年报介绍：期间卡片、生成步骤与历史/注意事项。 */
const REPORT_PERIODS = [
  {
    title: "月报",
    desc: "按自然月复盘：当月收益、主要交易与下月动作，适合每月固定回看一次。",
  },
  {
    title: "年报",
    desc: "按自然年汇总：全年收益、交易节奏与配置变化，适合年末回顾与来年规划。",
  },
  {
    title: "历史报告",
    desc: "每次生成都会留存，随时回看；报告会标注生成时间与数据截至日。",
  },
];

const REPORT_STEPS = [
  {
    num: "01",
    title: "进入报告页",
    desc: "左侧「数据 → 月报」进入报告页，月报与年报在同一个页面切换。",
  },
  {
    num: "02",
    title: "选择期间",
    desc: "月报选月份；年报选年份，可年份平铺浏览，也可切到「单年浏览」逐年翻看。",
  },
  {
    num: "03",
    title: "生成报告",
    desc: "点「生成本期月报 / 年报」。排队中与生成中状态、实时进度在页面级同步，切换月报/年报或收起期间面板都不会丢。",
  },
  {
    num: "04",
    title: "查看详情",
    desc: "正文按模板生成，可展开「生成过程」查看工具与模型调用；失败会给出原因与下一步。",
  },
];

const REPORT_NOTES: Array<[string, string]> = [
  ["打开历史月报", "在月报页打开期间选择器，按月切换；有报告的月份会高亮，点报告条目即可查看。"],
  ["打开历史年报", "切到年报页，按年份平铺选择，或切「单年浏览」用前后箭头逐年查看。"],
  [
    "直接打开某一份报告",
    "报告页地址会带上 ?type=monthly 或 ?type=annual 与 reportId，复制链接即可直接打开同一份报告。",
  ],
  ["账单没覆盖本期", "完全没有本期账单时生成会失败，并提示先导入对应期间的账单；补导后重新生成即可。"],
  ["账单只覆盖一部分", "会按已有范围生成，正文与数据截至日会标注账单止日；补齐账单后重新生成可得到完整版本。"],
  ["年报与月报的期间", "月报只统计一个自然月，上一期是上个月；年报统计 1 月至 12 月，上一期是上一年。"],
];

export const FAQ = [
  {
    q: "支持哪些券商？数据安全吗？",
    a: "目前重点适配华泰等主流券商的对账单格式；文件在本地解析后入库，股东账号等敏感信息以 MD5 加密存储，不存明文。",
  },
  {
    q: "导入错误怎么办？隔离区是什么？",
    a: "系统认不出的摘要、对不上的余额行会进入「隔离区」，不会被猜测入库。你可以在隔离区补规则或修订后重跑，不需要重新上传文件。",
  },
  {
    q: "资金余额对不上会怎样？",
    a: "对账链断裂时，从断行起连续隔离到链尾，已核对的前缀保留，绝不带着错误余额继续入账。导入结果页会提示断在第几行、差多少钱。",
  },
  {
    q: "历史数据要按新口径重算怎么办？",
    a: "先撤销原批次再重新上传同一文件，就会按最新口径重新解析、对账、重建资产与回合。直接重传已导入过的账单不会重复写入。",
  },
  {
    q: "和券商 App 自带的统计有什么不同？",
    a: "券商统计通常只看单只盈亏；这里把所有流水串成一条链，统一口径计算回合、净值、收益率与归因，能看到跨标的、跨周期的真实交易画像。",
  },
  {
    q: "这个系统会给我投资建议吗？",
    a: `不会。${COMPLIANCE}`,
  },
];

type Theme = "light" | "dark";
const THEME_KEY = "sa.guide.theme";

function TopNav({
  authed,
  homeHref,
  theme,
  onToggleTheme,
}: {
  authed: boolean;
  homeHref: string;
  theme: Theme;
  onToggleTheme: () => void;
}) {
  return (
    <header className="guide-topbar">
      <div className="guide-container guide-topbar-inner">
        <a className="guide-brand" href="/guide" aria-label="交易复盘使用引导">
          <span className="guide-brand-mark" aria-hidden="true">静</span>
          <span className="guide-brand-text">
            <strong>交易复盘</strong>
            <small data-hideinmobile>个人复盘工作台</small>
          </span>
        </a>
        <nav className="guide-nav" aria-label="页面导航">
          <a href="#flow">主链路</a>
          <a href="#import">导入账单</a>
          <a href="#features">功能</a>
          <a href="#assistant">星星助手</a>
          <a href="#reports">报告</a>
          <a href="#faq">常见问题</a>
        </nav>
        <div className="guide-topbar-grow" data-hideinmobile />
        <button
          type="button"
          className="guide-theme-toggle"
          onClick={onToggleTheme}
          aria-label={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
          title={theme === "dark" ? "切换到浅色主题" : "切换到深色主题"}
        >
          {theme === "dark" ? "☀" : "◐"}
        </button>
        {authed ? (
          <a className="guide-btn guide-btn-primary" href={homeHref}>返回工作台</a>
        ) : (
          <>
            <a className="guide-btn guide-btn-ghost" href="/login">登录</a>
            <a className="guide-btn guide-btn-primary" href="/register">注册</a>
          </>
        )}
      </div>
    </header>
  );
}

function Hero({ authed }: { authed: boolean }) {
  return (
    <section className="guide-hero" id="hero">
      <div className="guide-container guide-hero-inner">
        <span className="guide-eyebrow">个人交易复盘工作台</span>
        <h1>把券商对账单，<br />变成看得懂的投资复盘</h1>
        <p className="guide-lead">
          导入一份华泰/中信等券商对账单，自动解析、对账、生成持仓回合与净值指标，让每一笔买卖都有迹可循。
        </p>
        <div className="guide-hero-cta">
          <a className="guide-btn guide-btn-primary" href={authed ? "/import" : "/register"}>
            立即导入账单
          </a>
          <a className="guide-btn guide-btn-ghost" href="#import">查看导入示例</a>
        </div>
        <p className="guide-hero-hint">3 分钟完成首次导入 · 支持银证转账 / 买卖 / 分红 / 配股全口径</p>
      </div>
    </section>
  );
}

function FlowDiagram() {
  return (
    <section id="flow" className="guide-section">
      <div className="guide-container">
        <div className="guide-section-head">
          <div className="guide-section-eyebrow">POST-LOGIN FLOW</div>
          <h2>登录之后，一条链路走完全部复盘</h2>
          <p>从导入一份账单开始，系统自动把原始流水变成资产、回合、净值与指标，你只需要专注复盘决策。</p>
        </div>
        <div className="guide-flow">
          {FLOW.map((node, i) => (
            <div className="guide-flow-item" key={node.title}>
              <div className={`guide-flow-node${node.core ? " is-core" : ""}`}>
                {node.core ? <span className="guide-flow-badge">核心入口</span> : null}
                <div className="guide-flow-ico" aria-hidden="true">{node.icon}</div>
                <h3>{node.title}</h3>
                <p>{node.desc}</p>
              </div>
              {i < FLOW.length - 1 ? (
                <div className={`guide-flow-arrow${node.core ? " is-main" : ""}`} aria-hidden="true">→</div>
              ) : null}
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

function ImportComparison() {
  return (
    <section id="import" className="guide-section">
      <div className="guide-container">
        <div className="guide-section-head">
          <div className="guide-section-eyebrow">CORE ENTRY</div>
          <h2>导入账单：一份对账单的解析之旅</h2>
          <p>不是把 Excel 原样塞进数据库，而是认列 → 认类型 → 对账 → 落账/隔离，每一步都可核对。</p>
        </div>
        <div className="guide-import-block">
          <div className="guide-compare">
            <div className="guide-compare-col">
              <div className="guide-compare-figure">
                <img
                  src="/guide/bill-raw.png"
                  alt="华泰证券对账单原始表格，含日期、币种、证券代码、摘要、成交数量、成交均价、佣金、印花税、其他费、发生金额、资金余额等列"
                  width={1338}
                  height={1106}
                  loading="lazy"
                  decoding="async"
                />
              </div>
              <div className="guide-compare-caption"><strong>你导出的</strong>券商对账单（华泰示例）</div>
            </div>
            <div className="guide-process" aria-hidden="true">
              {["认列", "认类型", "对账", "落账·隔离"].map((label, i) => (
                <div className="guide-process-step" key={label}>
                  <div className="guide-step-pill">{label}</div>
                  {i < 3 ? <div className="guide-step-arrow">↓</div> : null}
                </div>
              ))}
            </div>
            <div className="guide-compare-col">
              <div className="guide-compare-figure">
                <img
                  src="/guide/bill-parsed.png"
                  alt="解析后的结构化账本表格，含 trade_date、security_code、security_name、summary、summary_code、side、quantity_units、price_units、amount_units、cash_balance_units 等字段"
                  width={2350}
                  height={934}
                  loading="lazy"
                  decoding="async"
                />
              </div>
              <div className="guide-compare-caption"><strong>系统得到的</strong>结构化账本（字段归一 / 金额标度 / 方向识别）</div>
            </div>
          </div>

          <div className="guide-process-grid">
            {PROCESS.map((p) => (
              <div className="guide-pcard" key={p.num}>
                <div className="guide-pcard-num">{p.num}</div>
                <h3>{p.title}</h3>
                <p>{p.desc}</p>
                <code>{p.code}</code>
              </div>
            ))}
          </div>

          <div className="guide-mapping">
            <h3>解析结果 · 字段映射一览</h3>
            <table className="guide-mtable">
              <thead>
                <tr><th>原始对账单列</th><th>解析后字段</th><th>说明</th></tr>
              </thead>
              <tbody>
                {MAPPING.map(([col, field, desc]) => (
                  <tr key={field}>
                    <td>{col}</td>
                    <td><code>{field}</code></td>
                    <td>{desc}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </section>
  );
}

/**
 * 功能截图轮播：左右按钮或拖拽切换，索引取模实现无限循环；单张时只展示图片。
 * 桌面端 hover 停留 1 秒后通过 portal 在视口中央弹出一张放大预览（不受卡片 overflow 裁剪）。
 */
function ShotCarousel({ shots, label }: { shots: Shot[]; label: string }): ReactElement {
  const [index, setIndex] = useState(0);
  const [zoomed, setZoomed] = useState(false);
  const dragStartX = useRef<number | null>(null);
  const zoomTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const total = shots.length;
  const hasMultiple = total > 1;
  const shot = shots[index];

  const go = (step: number): void => setIndex((i) => (i + step + total) % total);

  const cancelZoomTimer = (): void => {
    if (zoomTimer.current !== null) {
      clearTimeout(zoomTimer.current);
      zoomTimer.current = null;
    }
  };

  /** hover 停留 1 秒后再弹出放大预览，避免快速划过时反复闪出。 */
  const scheduleZoom = (): void => {
    cancelZoomTimer();
    zoomTimer.current = setTimeout(() => setZoomed(true), 1000);
  };

  useEffect(() => cancelZoomTimer, []);

  return (
    <div className="guide-carousel" role="group" aria-roledescription="carousel" aria-label={label}>
      <div
        className="guide-carousel-viewport"
        onMouseEnter={() => {
          if (dragStartX.current === null) scheduleZoom();
        }}
        onMouseLeave={() => {
          cancelZoomTimer();
          setZoomed(false);
          dragStartX.current = null;
        }}
        onPointerDown={(e) => {
          cancelZoomTimer();
          dragStartX.current = e.clientX;
          setZoomed(false);
          e.currentTarget.setPointerCapture?.(e.pointerId);
        }}
        onPointerUp={(e) => {
          const start = dragStartX.current;
          dragStartX.current = null;
          if (start !== null && Math.abs(e.clientX - start) >= 40) {
            go(e.clientX < start ? 1 : -1);
          }
          if (e.pointerType === "mouse") scheduleZoom();
        }}
      >
        <img
          key={shot.src}
          className="guide-carousel-img"
          src={shot.src}
          alt={shot.alt}
          width={shot.width}
          height={shot.height}
          loading="lazy"
          draggable={false}
        />
      </div>
      {hasMultiple ? (
        <>
          <button
            type="button"
            className="guide-carousel-btn is-prev"
            aria-label="上一张截图"
            onClick={() => go(-1)}
          >
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <path d="M10 3 5 8l5 5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <button
            type="button"
            className="guide-carousel-btn is-next"
            aria-label="下一张截图"
            onClick={() => go(1)}
          >
            <svg viewBox="0 0 16 16" aria-hidden="true">
              <path d="m6 3 5 5-5 5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <div className="guide-carousel-dots">
            {shots.map((s, i) => (
              <button
                key={s.src}
                type="button"
                className={`guide-carousel-dot${i === index ? " is-active" : ""}`}
                aria-label={`第 ${i + 1} 张截图`}
                aria-current={i === index}
                onClick={() => setIndex(i)}
              />
            ))}
          </div>
        </>
      ) : null}
      {zoomed
        ? createPortal(
            <div className="guide-carousel-zoom" aria-hidden="true">
              <img src={shot.src} alt="" width={shot.width} height={shot.height} />
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}

function FeatureCards() {
  return (
    <section id="features" className="guide-section">
      <div className="guide-container">
        <div className="guide-section-head">
          <div className="guide-section-eyebrow">FEATURES</div>
          <h2>一套覆盖全周期的复盘工具</h2>
          <p>从流水到净值，从回合格局到收益归因，所有页面读取同一套账本口径，数值处处一致。</p>
        </div>
        <div className="guide-features">
          {FEATURES.map((f) => (
            <div className="guide-fcard" key={f.title}>
              <ShotCarousel shots={f.shots} label={`${f.title}截图`} />
              <div className="guide-fcard-body">
                <h3>{f.title}</h3>
                <p>{f.desc}</p>
              </div>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

function StarAssistantSection() {
  return (
    <section id="assistant" className="guide-section">
      <div className="guide-container">
        <div className="guide-section-head">
          <div className="guide-section-eyebrow">AI ASSISTANT</div>
          <h2>星星助手：直接问你的账单</h2>
          <p>不用自己翻图表。用一句话提问，星星助手基于你的账单、回合、指标与归因作答，关键数字标注数据来源。</p>
        </div>
        <div className="guide-assistant-grid">
          <ul className="guide-assistant-points">
            <li><b>自然语言提问</b>：这个月赚了多少、哪只股票贡献最大、追涨的胜率如何。</li>
            <li><b>只答你的数据</b>：答案取自账单证据包，不自造数字，引用可追溯到回合、旗标或归因。</li>
            <li><b>随叫随到</b>：右下角悬浮窗随时唤起；大屏可固定到右侧，边看图边问。</li>
            <li><b>问答可回溯</b>：历史对话自动留存，随时回看当时的结论与出处。</li>
          </ul>
          <div className="guide-assistant-demo" aria-label="星星助手对话示意">
            <div className="guide-bubble is-user">这季度追涨的几笔表现怎么样？</div>
            <div className="guide-bubble is-assistant">
              <span className="guide-bubble-name">星星助手</span>
              按买卖旗标筛出本季度的追涨买入，列出笔数、胜率与主要盈亏来源，关键数字标注出处，可直接跳到对应回合查看明细。
            </div>
            <p className="guide-assistant-hint">示意效果 · 助手仅做复盘解读，不构成投资建议</p>
          </div>
        </div>
      </div>
    </section>
  );
}

function ReportSection() {
  return (
    <section id="reports" className="guide-section">
      <div className="guide-container">
        <div className="guide-section-head">
          <div className="guide-section-eyebrow">MONTHLY / ANNUAL REPORT</div>
          <h2>月报与年报：把复盘沉淀成一份报告</h2>
          <p>
            在报告页按月或按年生成一份复盘正文，收益、交易与归因结论沉淀在同一条阅读动线上，随时回看。
          </p>
        </div>
        <div className="guide-steps">
          {REPORT_PERIODS.map((item, i) => (
            <div className="guide-step" key={item.title}>
              <span className="guide-step-index" aria-hidden="true">{i + 1}</span>
              <h3>{item.title}</h3>
              <p>{item.desc}</p>
            </div>
          ))}
        </div>
        <div className="guide-process-grid">
          {REPORT_STEPS.map((step) => (
            <div className="guide-pcard" key={step.num}>
              <div className="guide-pcard-num">{step.num}</div>
              <h3>{step.title}</h3>
              <p>{step.desc}</p>
            </div>
          ))}
        </div>
        <div className="guide-mapping">
          <h3>历史报告、深链与注意事项</h3>
          <table className="guide-mtable guide-mtable-reports">
            <thead>
              <tr><th>场景</th><th>怎么做 / 会看到什么</th></tr>
            </thead>
            <tbody>
              {REPORT_NOTES.map(([scene, desc]) => (
                <tr key={scene}>
                  <td>{scene}</td>
                  <td>{desc}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}

function Steps() {
  return (
    <section id="start" className="guide-section">
      <div className="guide-container">
        <div className="guide-section-head">
          <div className="guide-section-eyebrow">GET STARTED</div>
          <h2>三步开始你的第一次复盘</h2>
        </div>
        <div className="guide-steps">
          {STEPS.map((s, i) => (
            <div className="guide-step" key={s.title}>
              <span className="guide-step-index" aria-hidden="true">{i + 1}</span>
              <h3>{s.title}</h3>
              <p>{s.desc}</p>
            </div>
          ))}
        </div>
      </div>
    </section>
  );
}

function Faq() {
  return (
    <section id="faq" className="guide-section">
      <div className="guide-container">
        <div className="guide-section-head">
          <div className="guide-section-eyebrow">FAQ</div>
          <h2>常见问题</h2>
        </div>
        <div className="guide-faq">
          {FAQ.map((item) => (
            <details key={item.q}>
              <summary>{item.q}</summary>
              <p>{item.a}</p>
            </details>
          ))}
        </div>
      </div>
    </section>
  );
}

function ComplianceNote() {
  return (
    <section id="compliance" className="guide-section" aria-label="合规与风险提示">
      <div className="guide-container">
        <div className="guide-compliance" role="note">
          <h2>合规与风险提示</h2>
          <p>{COMPLIANCE}</p>
          <p className="guide-compliance-sub">
            您在系统中看到的任何收益率、回合盈亏、行为指标与归因结果，均为对历史数据的统计与呈现，
            不代表对未来收益的任何预测或承诺。请基于自身独立判断做出投资决策，并自行承担投资风险。
          </p>
        </div>
      </div>
    </section>
  );
}

function CtaFooter({ authed, homeHref }: { authed: boolean; homeHref: string }) {
  const [demoPending, setDemoPending] = useState(false);
  const [demoError, setDemoError] = useState(false);

  /** 一键 demo 登录：立即发起登录请求，成功后带着令牌进入工作台。 */
  async function demoLogin(): Promise<void> {
    setDemoPending(true);
    setDemoError(false);
    try {
      const result = await api.auth.login(DEMO_ACCOUNT);
      saveTokens(result);
      window.location.assign(homeHref);
    } catch {
      setDemoError(true);
    } finally {
      setDemoPending(false);
    }
  }

  return (
    <>
      <section className="guide-section">
        <div className="guide-container">
          <div className="guide-cta">
            <h2>现在，导入你的第一份对账单</h2>
            <p>免费注册，3 分钟完成首次导入，让每一笔买卖都有迹可循。</p>
            <div className="guide-cta-row">
              {authed ? (
                <a className="guide-btn guide-btn-primary" href={homeHref}>进入工作台</a>
              ) : (
                <>
                  <a className="guide-btn guide-btn-primary" href="/register">免费注册开始</a>
                  <a className="guide-btn guide-btn-ghost" href="/login">已有账号，去登录</a>
                </>
              )}
            </div>
            {authed ? null : (
              <div className="guide-cta-demo">
                <button
                  type="button"
                  className="guide-demo-link"
                  onClick={() => void demoLogin()}
                  disabled={demoPending}
                >
                  {demoPending ? "正在登录…" : "用demo账号体验"}
                </button>
                {demoError ? (
                  <p className="guide-demo-error" role="alert">
                    登录失败，请稍后重试，或注册自己的账号。
                  </p>
                ) : null}
              </div>
            )}
          </div>
        </div>
      </section>
      <footer className="guide-footer">
        <div className="guide-container guide-footer-inner">
          <span>© 2026 交易复盘 · 个人复盘工作台</span>
          <span className="guide-footer-links">
            <a href="#flow">主链路</a> · <a href="#import">导入说明</a> · <a href="#features">功能</a> · <a href="#assistant">星星助手</a> · <a href="#reports">月报·年报</a> · <a href="#faq">常见问题</a>
          </span>
        </div>
        <div className="guide-container">
          <p className="guide-footer-compliance">本系统不构成任何投资建议。投资有风险，入市需谨慎。</p>
          <p className="guide-footer-compliance">
            <a
              href="https://beian.miit.gov.cn/"
              target="_blank"
              rel="noreferrer noopener"
            >
              蜀ICP备2026075080号-1
            </a>
            <span className="guide-footer-sep">·</span>
            <a
              href="http://www.beian.gov.cn/portal/recordQuery"
              target="_blank"
              rel="noreferrer noopener"
            >
              川公网安备51015602002516号
            </a>
          </p>
        </div>
      </footer>
    </>
  );
}

export function GuideApp(): ReactElement {
  const { authed, homeHref } = useGuideAuth();
  const [theme, setTheme] = useState<Theme>("light");

  useEffect(() => {
    let initial: Theme = "light";
    try {
      initial = window.localStorage.getItem(THEME_KEY) === "dark" ? "dark" : "light";
    } catch {
      initial = "light";
    }
    setTheme(initial);
    document.documentElement.setAttribute("data-theme", initial);
  }, []);

  function toggleTheme(): void {
    const next: Theme = theme === "dark" ? "light" : "dark";
    setTheme(next);
    document.documentElement.setAttribute("data-theme", next);
    try {
      window.localStorage.setItem(THEME_KEY, next);
    } catch {
      /* 隐私模式忽略写入失败 */
    }
  }

  return (
    <div className="guide-page">
      <a className="guide-skip" href="#guide-main">跳到主要内容</a>
      <TopNav authed={authed} homeHref={homeHref} theme={theme} onToggleTheme={toggleTheme} />
      <main id="guide-main">
        <Hero authed={authed} />
        <FlowDiagram />
        <ImportComparison />
        <FeatureCards />
        <StarAssistantSection />
        <ReportSection />
        <Steps />
        <Faq />
        <ComplianceNote />
        <CtaFooter authed={authed} homeHref={homeHref} />
      </main>
    </div>
  );
}
