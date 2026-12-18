import { useEffect, useState } from "react";
import {
  api,
  type AcceptanceReport,
  type DemoSeedResult,
  type ApiToken,
  type AuditEntry,
  type BackupItem,
  type BrandSettings,
  type BackupVerifyResult,
  type FeedbackEntry,
  type LlmSettings,
  type LlmTestResult,
  type Member,
  type QuotaItem,
  type QuotaSnapshot,
  type RetrievalCheckResult,
  type SessionUser,
  type Workspace,
} from "../lib/api";
import type { Brand } from "../lib/types";

type Props = {
  user: SessionUser;
  onClose: () => void;
  onSignedOut: () => void;
  onBrandUpdated?: (brand: Brand) => void;
  onWorkspacesChanged?: () => void;
  onRuntimeChanged?: () => void;
};

const ACTION_LABEL: Record<string, string> = {
  "auth.login": "登录",
  "auth.login_failed": "登录失败",
  "auth.logout": "退出",
  "document.upload": "上传文档",
  "document.delete": "删除文档",
  "workspace.create": "新建知识库",
  "workspace.update": "修改知识库",
  "workspace.delete": "删除知识库",
  "workspace.member_add": "授权知识库",
  "workspace.member_remove": "撤销知识库授权",
  "user.create": "新建成员",
  "user.delete": "删除成员",
  "user.quota_set": "设置成员配额",
  "user.password_reset": "重置密码",
  "user.password_change": "修改密码",
  "backup.export": "导出备份",
  "lexicon.update": "更新领域词典",
  "brand.update": "更新品牌",
  "brand.reset": "重置品牌",
  "brand.logo_update": "更新品牌 Logo",
  "brand.logo_reset": "移除品牌 Logo",
  "llm.update": "更新模型配置",
  "llm.reset": "恢复默认模型配置",
  "llm.test": "测试模型连接",
  "retrieval.check": "运行检索自测",
  "handover.download": "下载交付归档包",
  "acceptance.report": "导出验收报告",
  "demo.seed": "创建演示知识库",
};

const TABS = ["成员", "品牌", "模型", "验收", "演示", "令牌", "反馈", "审计", "备份"] as const;

function formatLastLogin(ts?: number | null): string {
  if (!ts) return "从未登录";
  const d = new Date(ts * 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function Settings({ user, onClose, onSignedOut, onBrandUpdated, onWorkspacesChanged, onRuntimeChanged }: Props) {
  const [tab, setTab] = useState<(typeof TABS)[number]>("成员");
  const [members, setMembers] = useState<Member[]>([]);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [auditTotal, setAuditTotal] = useState(0);
  const [auditActions, setAuditActions] = useState<string[]>([]);
  const [auditQuery, setAuditQuery] = useState("");
  const [auditAction, setAuditAction] = useState("");
  const [auditOffset, setAuditOffset] = useState(0);
  const [feedback, setFeedback] = useState<FeedbackEntry[]>([]);
  const [feedbackTotal, setFeedbackTotal] = useState(0);
  const [feedbackCounts, setFeedbackCounts] = useState({ up: 0, down: 0 });
  const [feedbackVerdict, setFeedbackVerdict] = useState("");
  const [feedbackQuery, setFeedbackQuery] = useState("");
  const [feedbackOffset, setFeedbackOffset] = useState(0);
  const [tokens, setTokens] = useState<ApiToken[]>([]);
  const [tokenName, setTokenName] = useState("");
  const [tokenDays, setTokenDays] = useState("30");
  const [newToken, setNewToken] = useState("");
  const [backups, setBackups] = useState<BackupItem[]>([]);
  const [backupInterval, setBackupInterval] = useState(24);
  const [backupKeep, setBackupKeep] = useState(7);
  const [backupBusy, setBackupBusy] = useState(false);
  const [backupVerifyResult, setBackupVerifyResult] = useState<BackupVerifyResult | null>(null);
  const [backupVerifyBusy, setBackupVerifyBusy] = useState(false);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceAccess, setWorkspaceAccess] = useState<Record<string, string[]>>({});
  const [myQuota, setMyQuota] = useState<QuotaSnapshot | null>(null);
  const [quotaItems, setQuotaItems] = useState<Record<string, QuotaItem>>({});
  const [quotaLimit, setQuotaLimit] = useState(0);
  const [lexiconText, setLexiconText] = useState("");
  const [lexiconMax, setLexiconMax] = useState(200);
  const [brandName, setBrandName] = useState("");
  const [brandTagline, setBrandTagline] = useState("");
  const [brandDefaults, setBrandDefaults] = useState({ name: "", tagline: "" });
  const [brandMax, setBrandMax] = useState({ name: 40, tagline: 80 });
  const [brandBusy, setBrandBusy] = useState(false);
  const [brandHasLogo, setBrandHasLogo] = useState(false);
  const [brandLogoUrl, setBrandLogoUrl] = useState("");
  const [brandMaxLogoKb, setBrandMaxLogoKb] = useState(512);
  const [brandLogoBusy, setBrandLogoBusy] = useState(false);
  const [brandLogoVersion, setBrandLogoVersion] = useState(0);
  const [acceptance, setAcceptance] = useState<AcceptanceReport | null>(null);
  const [acceptanceBusy, setAcceptanceBusy] = useState(false);
  const [handoverCustomer, setHandoverCustomer] = useState("");
  const [handoverSku, setHandoverSku] = useState("");
  const [handoverContact, setHandoverContact] = useState("");
  const [handoverDate, setHandoverDate] = useState("");
  const [demo, setDemo] = useState<DemoSeedResult | null>(null);
  const [demoBusy, setDemoBusy] = useState(false);
  const [llm, setLlm] = useState<LlmSettings | null>(null);
  const [llmBaseUrl, setLlmBaseUrl] = useState("");
  const [llmModel, setLlmModel] = useState("");
  const [llmApiKey, setLlmApiKey] = useState("");
  const [llmBusy, setLlmBusy] = useState(false);
  const [llmTestBusy, setLlmTestBusy] = useState(false);
  const [llmTest, setLlmTest] = useState<LlmTestResult | null>(null);
  const [checkWsId, setCheckWsId] = useState("");
  const [checkCases, setCheckCases] = useState("");
  const [checkResult, setCheckResult] = useState<RetrievalCheckResult | null>(null);
  const [checkBusy, setCheckBusy] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [role, setRole] = useState("member");
  const [ownPassword, setOwnPassword] = useState("");
  const [quotaEditId, setQuotaEditId] = useState<string | null>(null);
  const [quotaDraft, setQuotaDraft] = useState("");
  const [resetPwdId, setResetPwdId] = useState<string | null>(null);
  const [resetPwdDraft, setResetPwdDraft] = useState("");
  const [note, setNote] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const isAdmin = user.role === "admin";
  const handoverParams = new URLSearchParams();
  if (handoverCustomer.trim()) handoverParams.set("customer", handoverCustomer.trim());
  if (handoverSku.trim()) handoverParams.set("sku", handoverSku.trim());
  if (handoverContact.trim()) handoverParams.set("contact", handoverContact.trim());
  if (handoverDate.trim()) handoverParams.set("delivery_date", handoverDate.trim());
  const handoverHref = `/api/admin/handover${handoverParams.toString() ? `?${handoverParams.toString()}` : ""}`;

  async function load() {
    try {
      const me = await api.me();
      setMyQuota(me.quota ?? null);
      if (isAdmin) {
        const [m, a, w, q, lx, f, tk, bk, br, ac, lm] = await Promise.all([
          api.members(),
          api.audit(150),
          api.workspaces(),
          api.quota(),
          api.lexicon(),
          api.adminFeedback(50),
          api.tokens(),
          api.backups(),
          api.brandSettings(),
          api.acceptance(),
          api.llmSettings(),
        ]);
        setMembers(m.items);
        setAudit(a.items);
        setAuditTotal(a.total);
        setAuditActions(a.actions);
        setAuditOffset(0);
        setWorkspaces(w.items);
        setCheckWsId((current) => current || w.items[0]?.id || "");
        setQuotaItems(Object.fromEntries(q.items.map((item) => [item.user_id, item])));
        setQuotaLimit(q.limit);
        setLexiconText(lx.terms.join(", "));
        setLexiconMax(lx.max_terms);
        setBrandName(br.name);
        setBrandTagline(br.tagline);
        setBrandDefaults({ name: br.default_name, tagline: br.default_tagline });
        setBrandMax({ name: br.max_name, tagline: br.max_tagline });
        setBrandHasLogo(br.has_logo);
        setBrandLogoUrl(br.logo_url);
        setBrandMaxLogoKb(br.max_logo_kb);
        setBrandLogoVersion((v) => v + 1);
        setAcceptance(ac);
        setLlm(lm);
        setLlmBaseUrl(lm.base_url);
        setLlmModel(lm.model);
        setLlmApiKey("");
        setFeedback(f.items);
        setFeedbackTotal(f.total);
        setFeedbackCounts(f.counts);
        setFeedbackOffset(0);
        setTokens(tk.items);
        setBackups(bk.items);
        setBackupInterval(bk.interval_hours);
        setBackupKeep(bk.keep);
        const entries = await Promise.all(
          w.items.map(async (ws) => {
            const access = await api.workspaceMembers(ws.id);
            return [ws.id, access.items.map((item) => item.user_id)] as const;
          })
        );
        setWorkspaceAccess(Object.fromEntries(entries));
        const firstCheckWs = w.items[0]?.id ?? "";
        setCheckWsId((current) => current || firstCheckWs);
        if (firstCheckWs) {
          try {
            const history = await api.retrievalChecks(firstCheckWs, 1);
            setCheckResult(history.items[0] ?? null);
          } catch {
            /* history is optional; the self-test still works without it */
          }
        }
      }
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function loadAudit(offset: number) {
    try {
      const result = await api.audit(150, {
        q: auditQuery,
        action: auditAction,
        offset,
      });
      setAudit(result.items);
      setAuditTotal(result.total);
      setAuditActions(result.actions);
      setAuditOffset(offset);
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function createToken() {
    if (!tokenName.trim()) {
      setNote({ kind: "err", text: "请填写令牌用途名称" });
      return;
    }
    try {
      const result = await api.createToken(tokenName.trim(), Number(tokenDays));
      setNewToken(result.token);
      setTokenName("");
      setNote({ kind: "ok", text: "令牌已创建，明文只在下面显示这一次" });
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function revokeToken(id: string, name: string) {
    if (!window.confirm(`撤销令牌「${name}」？使用它的脚本会立即失效。`)) return;
    try {
      await api.revokeToken(id);
      if (newToken && tokens.find((item) => item.id === id)) setNewToken("");
      setNote({ kind: "ok", text: `已撤销令牌「${name}」` });
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function copyNewToken() {
    try {
      await navigator.clipboard.writeText(newToken);
      setNote({ kind: "ok", text: "令牌已复制到剪贴板" });
    } catch {
      setNote({ kind: "err", text: "复制失败，请手动选中上方令牌复制" });
    }
  }

  async function createServerBackup() {
    setBackupBusy(true);
    try {
      const result = await api.createBackup();
      setNote({ kind: "ok", text: `已创建服务器备份 ${result.item.name}` });
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBackupBusy(false);
    }
  }

  async function removeServerBackup(name: string) {
    if (!window.confirm(`删除服务器上的备份 ${name}？`)) return;
    try {
      await api.deleteBackup(name);
      setNote({ kind: "ok", text: `已删除备份 ${name}` });
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function verifyServerBackup(name: string) {
    setBackupVerifyBusy(true);
    try {
      const result = await api.verifyServerBackup(name);
      setBackupVerifyResult({ ...result, name });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBackupVerifyBusy(false);
    }
  }

  async function verifyUploadedBackup(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    setBackupVerifyBusy(true);
    try {
      const result = await api.verifyBackupFile(file);
      setBackupVerifyResult({ ...result, name: file.name });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBackupVerifyBusy(false);
    }
  }

  async function loadFeedback(offset: number) {
    try {
      const result = await api.adminFeedback(50, {
        q: feedbackQuery,
        verdict: feedbackVerdict,
        offset,
      });
      setFeedback(result.items);
      setFeedbackTotal(result.total);
      setFeedbackCounts(result.counts);
      setFeedbackOffset(offset);
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function addMember() {
    if (!email.trim() || password.length < 8) {
      setNote({ kind: "err", text: "邮箱必填，密码至少 8 位" });
      return;
    }
    try {
      await api.addMember(email.trim(), password, role);
      setEmail("");
      setPassword("");
      setNote({ kind: "ok", text: "成员已创建" });
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function removeMember(id: string) {
    if (!window.confirm("删除该成员？其会话会立即失效。")) return;
    try {
      await api.removeMember(id);
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function saveMemberQuota(memberId: string, value: number | null) {
    if (value !== null && (!Number.isInteger(value) || value < 0 || value > 100000)) {
      setNote({ kind: "err", text: "每日上限需为 0–100000 的整数；留空表示继承全局默认" });
      return;
    }
    try {
      await api.setMemberQuota(memberId, value);
      setQuotaEditId(null);
      setQuotaDraft("");
      setNote({
        kind: "ok",
        text: value === null ? "已恢复继承全局默认配额" : value === 0 ? "已设为不限次数" : `每日上限已设为 ${value} 次`,
      });
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  function submitQuotaDraft(memberId: string) {
    const raw = quotaDraft.trim();
    if (!raw) {
      void saveMemberQuota(memberId, null);
      return;
    }
    const parsed = Number(raw);
    if (!Number.isInteger(parsed)) {
      setNote({ kind: "err", text: "每日上限必须是整数" });
      return;
    }
    void saveMemberQuota(memberId, parsed);
  }

  async function resetMemberPassword(memberId: string, email: string) {
    if (resetPwdDraft.length < 8) {
      setNote({ kind: "err", text: "新密码至少 8 位" });
      return;
    }
    try {
      await api.resetPassword(memberId, resetPwdDraft);
      setResetPwdId(null);
      setResetPwdDraft("");
      setNote({ kind: "ok", text: `已重置 ${email} 的密码，旧会话已全部失效` });
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function toggleWorkspaceAccess(wsId: string, userId: string, enabled: boolean) {
    try {
      if (enabled) {
        await api.addWorkspaceMember(wsId, userId);
      } else {
        await api.removeWorkspaceMember(wsId, userId);
      }
      setNote({ kind: "ok", text: enabled ? "已授予知识库访问权限" : "已撤销知识库访问权限" });
      await load();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function saveLexicon() {
    const terms = lexiconText
      .split(/[,，\n]/)
      .map((item) => item.trim())
      .filter(Boolean);
    try {
      const result = await api.updateLexicon(terms);
      setLexiconText(result.terms.join(", "));
      setNote({
        kind: "ok",
        text: `领域词典已保存（${result.terms.length} 个词条），已重建 ${result.rebuilt_workspaces} 个知识库的词法索引`,
      });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  function applyBrandResult(result: BrandSettings) {
    setBrandName(result.name);
    setBrandTagline(result.tagline);
    setBrandDefaults({ name: result.default_name, tagline: result.default_tagline });
    setBrandHasLogo(result.has_logo);
    setBrandLogoUrl(result.logo_url);
    setBrandMaxLogoKb(result.max_logo_kb);
    setBrandLogoVersion((v) => v + 1);
    onBrandUpdated?.({
      name: result.name,
      tagline: result.tagline,
      has_logo: result.has_logo,
      logo_url: result.logo_url,
    });
  }

  async function uploadBrandLogo(event: React.ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;
    if (file.size > brandMaxLogoKb * 1024) {
      setNote({ kind: "err", text: `Logo 不能超过 ${brandMaxLogoKb} KB` });
      return;
    }
    setBrandLogoBusy(true);
    try {
      const result = await api.uploadBrandLogo(file);
      applyBrandResult(result);
      setNote({ kind: "ok", text: "Logo 已更新，登录页和顶栏会显示新 Logo" });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBrandLogoBusy(false);
    }
  }

  async function removeBrandLogo() {
    setBrandLogoBusy(true);
    try {
      const result = await api.resetBrandLogo();
      applyBrandResult(result);
      setNote({ kind: "ok", text: "Logo 已移除" });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBrandLogoBusy(false);
    }
  }

  async function saveBrand() {
    if (!brandName.trim()) {
      setNote({ kind: "err", text: "品牌名不能为空" });
      return;
    }
    setBrandBusy(true);
    try {
      const result = await api.updateBrand(brandName.trim(), brandTagline.trim());
      applyBrandResult(result);
      setNote({ kind: "ok", text: "品牌已保存，登录页和顶栏会显示新名称" });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBrandBusy(false);
    }
  }

  async function resetBrand() {
    setBrandBusy(true);
    try {
      const result = await api.resetBrand();
      applyBrandResult(result);
      setNote({ kind: "ok", text: "已恢复部署时的默认品牌（含移除 Logo）" });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBrandBusy(false);
    }
  }

  function applyLlmResult(result: LlmSettings) {
    setLlm(result);
    setLlmBaseUrl(result.base_url);
    setLlmModel(result.model);
    setLlmApiKey("");
    setLlmTest(null);
    onRuntimeChanged?.();
  }

  async function testLlm() {
    if (!llmBaseUrl.trim() || !llmModel.trim()) {
      setNote({ kind: "err", text: "Base URL 和模型名称不能为空" });
      return;
    }
    setLlmTestBusy(true);
    try {
      const result = await api.testLlm({
        base_url: llmBaseUrl.trim(),
        model: llmModel.trim(),
        api_key: llmApiKey.trim(),
      });
      setLlmTest(result);
      if (result.ok) {
        setNote({
          kind: "ok",
          text: `模型连接成功（${result.latency_ms} ms），本次测试未保存配置`,
        });
      } else {
        setNote({ kind: "err", text: result.error || "模型连接失败" });
      }
    } catch (error) {
      setLlmTest(null);
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setLlmTestBusy(false);
    }
  }

  async function saveLlm() {
    if (!llmBaseUrl.trim() || !llmModel.trim()) {
      setNote({ kind: "err", text: "Base URL 和模型名称不能为空" });
      return;
    }
    setLlmBusy(true);
    try {
      const result = await api.updateLlm(llmBaseUrl.trim(), llmModel.trim(), llmApiKey.trim());
      applyLlmResult(result);
      setNote({ kind: "ok", text: "模型配置已保存并立即生效，无需重启" });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setLlmBusy(false);
    }
  }

  async function resetLlm() {
    setLlmBusy(true);
    try {
      const result = await api.resetLlm();
      applyLlmResult(result);
      setNote({ kind: "ok", text: "已恢复部署环境变量里的默认模型配置" });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setLlmBusy(false);
    }
  }

  async function runRetrievalCheck() {
    if (!checkWsId) {
      setNote({ kind: "err", text: "请先选择要自测的知识库" });
      return;
    }
    if (!checkCases.trim()) {
      setNote({ kind: "err", text: "请填写至少一条「问题 | 期望关键词」" });
      return;
    }
    setCheckBusy(true);
    try {
      const result = await api.retrievalCheck(checkWsId, checkCases);
      setCheckResult(result);
      setNote({
        kind: result.failed === 0 ? "ok" : "err",
        text: `检索自测完成：${result.passed}/${result.total} 命中（${result.elapsed_ms} ms）`,
      });
    } catch (error) {
      setCheckResult(null);
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setCheckBusy(false);
    }
  }

  async function loadRetrievalHistory(wsId: string) {
    try {
      const history = await api.retrievalChecks(wsId, 1);
      setCheckResult(history.items[0] ?? null);
    } catch {
      setCheckResult(null);
    }
  }

  function fillDemoCheckCases() {
    setCheckCases(
      [
        "员工入职满一年有几天年假？ | 5 天",
        "经理出差去上海住宿标准是多少？ | 450 元",
        "公司电脑密码最少几位？ | 12 位",
      ].join("\n")
    );
  }

  async function refreshAcceptance() {
    setAcceptanceBusy(true);
    try {
      setAcceptance(await api.acceptance());
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setAcceptanceBusy(false);
    }
  }

  async function seedDemoWorkspace() {
    setDemoBusy(true);
    try {
      const result = await api.demoWorkspace();
      setDemo(result);
      onWorkspacesChanged?.();
      setNote({
        kind: "ok",
        text: result.created_workspace
          ? `已创建「${result.workspace_name}」，新增 ${result.added.length} 篇演示文档`
          : `演示知识库已存在，跳过 ${result.skipped.length} 篇已有文档`,
      });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setDemoBusy(false);
    }
  }

  async function changeOwn() {
    if (ownPassword.length < 8) {
      setNote({ kind: "err", text: "新密码至少 8 位" });
      return;
    }
    try {
      await api.changeOwnPassword(ownPassword);
      setOwnPassword("");
      setNote({ kind: "ok", text: "密码已修改，其他设备上的登录已失效" });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function signOut() {
    try {
      await api.logout();
    } finally {
      onSignedOut();
    }
  }

  return (
    <div className="fixed inset-0 z-40 flex items-center justify-center bg-slate-900/30 px-4">
      <div className="flex max-h-[86vh] w-full max-w-2xl flex-col rounded-lg border border-slate-200 bg-white shadow-xl">
        <header className="flex shrink-0 items-center gap-3 border-b border-slate-200 px-5 py-3">
          <h2 className="text-[13px] font-semibold text-ink-900">设置</h2>
          <span className="font-mono text-[10px] text-ink-300">{user.email}</span>
          <button
            type="button"
            onClick={onClose}
            className="ml-auto text-[11px] text-ink-400 hover:text-ink-700"
          >
            关闭
          </button>
        </header>

        <div className="flex shrink-0 gap-1 border-b border-slate-200 px-5 pt-2">
          {TABS.map((item) => (
            <button
              key={item}
              type="button"
              onClick={() => setTab(item)}
              className={[
                "rounded-t px-3 py-1.5 text-[11px]",
                tab === item
                  ? "border-b-2 border-ink-900 font-medium text-ink-900"
                  : "text-ink-400 hover:text-ink-700",
              ].join(" ")}
            >
              {item}
            </button>
          ))}
        </div>

        <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
          {note && (
            <p
              className={[
                "mb-3 rounded px-3 py-2 text-[11px]",
                note.kind === "ok"
                  ? "bg-emerald-50 text-emerald-700"
                  : "bg-red-50 text-red-600",
              ].join(" ")}
            >
              {note.text}
            </p>
          )}

          {tab === "成员" && (
            <div className="space-y-4">
              {myQuota && (
                <p className="rounded border border-slate-100 bg-slate-50 px-3 py-2 text-[11px] text-ink-500">
                  今日问答额度：
                  {myQuota.limit > 0
                    ? `已用 ${myQuota.used} / ${myQuota.limit}，剩余 ${myQuota.remaining ?? 0}`
                    : `已发起 ${myQuota.used} 次请求（未设上限）`}
                  <span className="ml-2 text-[10px] text-ink-300">按自然日重置</span>
                </p>
              )}
              <section>
                <h3 className="text-[11px] font-medium text-ink-600">我的密码</h3>
                <div className="mt-2 flex gap-2">
                  <input
                    type="password"
                    value={ownPassword}
                    onChange={(event) => setOwnPassword(event.target.value)}
                    placeholder="新密码（至少 8 位）"
                    className="min-w-0 flex-1 rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                  />
                  <button
                    type="button"
                    onClick={changeOwn}
                    className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white"
                  >
                    修改
                  </button>
                </div>
              </section>

              {isAdmin && (
                <>
                  <section>
                    <h3 className="text-[11px] font-medium text-ink-600">领域词典</h3>
                    <p className="mt-1 text-[10px] leading-relaxed text-ink-400">
                      专有名词、产品型号或内部术语，用逗号分隔，最多 {lexiconMax} 个（每个 2–30 字）。
                      保存后立即重建各知识库的词法索引；原字符级分词保留，词典词额外作为整词加权。
                    </p>
                    <div className="mt-2 flex gap-2">
                      <textarea
                        value={lexiconText}
                        onChange={(event) => setLexiconText(event.target.value)}
                        rows={2}
                        placeholder="例如：混合检索, 工单系统, FastAPI"
                        className="min-w-0 flex-1 resize-y rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                      />
                      <button
                        type="button"
                        onClick={() => void saveLexicon()}
                        className="self-start rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white"
                      >
                        保存
                      </button>
                    </div>
                  </section>

                  <section>
                    <h3 className="text-[11px] font-medium text-ink-600">新增成员</h3>
                    <div className="mt-2 flex flex-wrap gap-2">
                      <input
                        value={email}
                        onChange={(event) => setEmail(event.target.value)}
                        placeholder="邮箱"
                        className="min-w-[160px] flex-1 rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                      />
                      <input
                        type="password"
                        value={password}
                        onChange={(event) => setPassword(event.target.value)}
                        placeholder="初始密码"
                        className="min-w-[120px] flex-1 rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                      />
                      <select
                        value={role}
                        onChange={(event) => setRole(event.target.value)}
                        className="rounded border border-slate-200 px-2 py-1.5 text-[12px]"
                      >
                        <option value="member">成员</option>
                        <option value="admin">管理员</option>
                      </select>
                      <button
                        type="button"
                        onClick={addMember}
                        className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white"
                      >
                        添加
                      </button>
                    </div>
                  </section>

                  <section>
                    <h3 className="text-[11px] font-medium text-ink-600">成员列表</h3>
                    <p className="mt-1 text-[10px] text-ink-400">
                      今日用量为问答 / Agent / 团队任务等生成入口的请求次数，按自然日重置。成员可单独设每日上限（0 表示不限；留空或恢复默认则继承全局默认 {quotaLimit > 0 ? quotaLimit : "不限"}）。
                    </p>
                    <ul className="mt-2 divide-y divide-slate-100">
                      {members.map((member) => {
                        const quota = quotaItems[member.id];
                        const limit = quota?.limit ?? quotaLimit;
                        const editing = quotaEditId === member.id;
                        return (
                          <li key={member.id} className="py-2">
                            <div className="flex items-start gap-2">
                              <div className="min-w-0 flex-1">
                                <p className="truncate text-[12px] text-ink-700">{member.email}</p>
                                <p className="mt-0.5 font-mono text-[9px] text-ink-300">
                                  上次登录 {formatLastLogin(member.last_login_at)}
                                </p>
                              </div>
                              <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
                                <span className="rounded bg-slate-50 px-1.5 py-0.5 text-[10px] text-ink-400">
                                  今日 {quota?.used ?? 0}
                                  {limit > 0 ? `/${limit}` : " · 不限"}
                                  {quota?.daily_quota != null ? " · 独立" : ""}
                                </span>
                                <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-ink-500">
                                  {member.role === "admin" ? "管理员" : "成员"}
                                </span>
                                {member.id !== user.id && (
                                  <button
                                    type="button"
                                    onClick={() => {
                                      if (resetPwdId === member.id) {
                                        setResetPwdId(null);
                                        setResetPwdDraft("");
                                      } else {
                                        setResetPwdId(member.id);
                                        setResetPwdDraft("");
                                        setQuotaEditId(null);
                                      }
                                    }}
                                    className="text-[10px] text-ink-300 hover:text-accent-600"
                                  >
                                    {resetPwdId === member.id ? "收起" : "重置密码"}
                                  </button>
                                )}
                                <button
                                  type="button"
                                  onClick={() => {
                                    if (editing) {
                                      setQuotaEditId(null);
                                      setQuotaDraft("");
                                    } else {
                                      setQuotaEditId(member.id);
                                      setQuotaDraft(member.daily_quota == null ? "" : String(member.daily_quota));
                                      setResetPwdId(null);
                                    }
                                  }}
                                  className="text-[10px] text-ink-300 hover:text-accent-600"
                                >
                                  {editing ? "收起" : "配额"}
                                </button>
                                <button
                                  type="button"
                                  onClick={() => void removeMember(member.id)}
                                  className="text-[10px] text-ink-300 hover:text-red-500"
                                >
                                  删除
                                </button>
                              </div>
                            </div>
                            {resetPwdId === member.id && (
                              <div className="mt-1.5 rounded border border-slate-200 bg-slate-50 px-2 py-1.5">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="text-[10px] text-ink-500">新密码</span>
                                  <input
                                    type="password"
                                    value={resetPwdDraft}
                                    onChange={(event) => setResetPwdDraft(event.target.value)}
                                    onKeyDown={(event) =>
                                      event.key === "Enter" && void resetMemberPassword(member.id, member.email)
                                    }
                                    placeholder="至少 8 位"
                                    className="w-40 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-[11px] outline-none focus:border-accent-400"
                                  />
                                  <button
                                    type="button"
                                    onClick={() => void resetMemberPassword(member.id, member.email)}
                                    className="rounded bg-ink-900 px-2 py-0.5 text-[10px] text-white"
                                  >
                                    确认重置
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setResetPwdId(null);
                                      setResetPwdDraft("");
                                    }}
                                    className="text-[10px] text-ink-400"
                                  >
                                    取消
                                  </button>
                                </div>
                                <p className="mt-1 text-[10px] text-ink-400">
                                  重置后该成员所有已登录会话立即失效，需用新密码重新登录。
                                </p>
                              </div>
                            )}
                            {editing && (
                              <div className="mt-1.5 rounded border border-slate-200 bg-slate-50 px-2 py-1.5">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="text-[10px] text-ink-500">每日上限</span>
                                  <input
                                    type="number"
                                    min={0}
                                    max={100000}
                                    step={1}
                                    value={quotaDraft}
                                    onChange={(event) => setQuotaDraft(event.target.value)}
                                    onKeyDown={(event) => event.key === "Enter" && submitQuotaDraft(member.id)}
                                    placeholder={`继承默认（${quotaLimit > 0 ? quotaLimit : "不限"}）`}
                                    className="w-32 rounded border border-slate-200 bg-white px-1.5 py-0.5 text-[11px] outline-none focus:border-accent-400"
                                  />
                                  <button
                                    type="button"
                                    onClick={() => submitQuotaDraft(member.id)}
                                    className="rounded bg-ink-900 px-2 py-0.5 text-[10px] text-white"
                                  >
                                    保存
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => void saveMemberQuota(member.id, null)}
                                    className="rounded border border-slate-200 bg-white px-2 py-0.5 text-[10px] text-ink-500 hover:bg-slate-100"
                                  >
                                    继承默认
                                  </button>
                                  <button
                                    type="button"
                                    onClick={() => {
                                      setQuotaEditId(null);
                                      setQuotaDraft("");
                                    }}
                                    className="text-[10px] text-ink-400"
                                  >
                                    取消
                                  </button>
                                </div>
                                <p className="mt-1 text-[10px] text-ink-400">
                                  填 0 表示该成员不限次数；留空保存等同于继承默认。
                                </p>
                              </div>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </section>

                  <section>
                    <h3 className="text-[11px] font-medium text-ink-600">知识库访问权限</h3>
                    <p className="mt-1 text-[10px] leading-relaxed text-ink-400">
                      普通成员只能访问被勾选的知识库；管理员默认可访问全部。
                    </p>
                    <div className="mt-2 space-y-2">
                      {workspaces.map((ws) => {
                        const candidates = members.filter((member) => member.role !== "admin");
                        const granted = workspaceAccess[ws.id] ?? [];
                        return (
                          <div key={ws.id} className="rounded-lg border border-slate-100 bg-slate-50/60 px-3 py-2">
                            <p className="text-[11px] font-medium text-ink-700">{ws.name}</p>
                            {candidates.length === 0 ? (
                              <p className="mt-1 text-[10px] text-ink-300">暂无普通成员</p>
                            ) : (
                              <div className="mt-1.5 flex flex-wrap gap-x-3 gap-y-1">
                                {candidates.map((member) => (
                                  <label key={member.id} className="flex items-center gap-1 text-[11px] text-ink-600">
                                    <input
                                      type="checkbox"
                                      checked={granted.includes(member.id)}
                                      onChange={(event) =>
                                        void toggleWorkspaceAccess(ws.id, member.id, event.target.checked)
                                      }
                                    />
                                    {member.email}
                                  </label>
                                ))}
                              </div>
                            )}
                          </div>
                        );
                      })}
                      {workspaces.length === 0 && (
                        <p className="text-[10px] text-ink-300">暂无知识库</p>
                      )}
                    </div>
                  </section>
                </>
              )}

              <button
                type="button"
                onClick={() => void signOut()}
                className="w-full rounded border border-slate-200 py-2 text-[11px] text-ink-500 hover:bg-slate-50"
              >
                退出登录
              </button>
            </div>
          )}

          {tab === "品牌" && (
            <div className="space-y-4">
              {!isAdmin ? (
                <p className="text-[11px] text-ink-400">仅管理员可修改品牌设置。</p>
              ) : (
                <section>
                  <h3 className="text-[11px] font-medium text-ink-600">渠道白标</h3>
                  <p className="mt-1 text-[10px] leading-relaxed text-ink-400">
                    登录页、顶栏、空聊天页和浏览器标题显示的品牌名与副标题。保存后写入 SQLite，
                    优先于部署时的环境变量；恢复默认可回到 KD_BRAND_NAME / KD_BRAND_TAGLINE。
                  </p>
                  <label className="mt-3 block text-[11px] font-medium text-ink-600">
                    品牌名
                    <input
                      value={brandName}
                      onChange={(event) => setBrandName(event.target.value)}
                      maxLength={brandMax.name}
                      placeholder="例如：云岭知识台"
                      className="mt-1 w-full rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                    />
                  </label>
                  <label className="mt-3 block text-[11px] font-medium text-ink-600">
                    副标题
                    <input
                      value={brandTagline}
                      onChange={(event) => setBrandTagline(event.target.value)}
                      maxLength={brandMax.tagline}
                      placeholder="例如：企业私有化 AI 知识库"
                      className="mt-1 w-full rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                    />
                  </label>
                  <div className="mt-4 rounded border border-slate-100 bg-slate-50 p-3">
                    <div className="text-[11px] font-medium text-ink-600">品牌 Logo</div>
                    <div className="mt-2 flex items-center gap-3">
                      <div className="flex h-12 w-28 items-center justify-center rounded border border-slate-200 bg-white">
                        {brandHasLogo && brandLogoUrl ? (
                          <img
                            src={`${brandLogoUrl}?v=${brandLogoVersion}`}
                            alt="当前 Logo"
                            className="max-h-10 max-w-[100px] object-contain"
                          />
                        ) : (
                          <span className="text-[10px] text-ink-300">未上传</span>
                        )}
                      </div>
                      <div className="min-w-0 flex-1">
                        <input
                          type="file"
                          accept="image/png,image/jpeg,image/webp"
                          disabled={brandLogoBusy}
                          onChange={(event) => void uploadBrandLogo(event)}
                          className="block w-full text-[10px] text-ink-500 file:mr-2 file:rounded file:border-0 file:bg-ink-900 file:px-2 file:py-1 file:text-[10px] file:text-white disabled:opacity-40"
                        />
                        <p className="mt-1 text-[10px] leading-relaxed text-ink-400">
                          支持 PNG / JPEG / WebP，不超过 {brandMaxLogoKb} KB；保存在数据库里，随备份一起走。
                        </p>
                      </div>
                      {brandHasLogo && (
                        <button
                          type="button"
                          disabled={brandLogoBusy}
                          onClick={() => void removeBrandLogo()}
                          className="rounded border border-slate-200 px-2 py-1 text-[10px] text-ink-500 hover:bg-white disabled:opacity-40"
                        >
                          移除
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="mt-3 flex items-center gap-2">
                    <button
                      type="button"
                      disabled={brandBusy}
                      onClick={() => void saveBrand()}
                      className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white disabled:opacity-40"
                    >
                      {brandBusy ? "保存中…" : "保存品牌"}
                    </button>
                    <button
                      type="button"
                      disabled={brandBusy}
                      onClick={() => void resetBrand()}
                      className="rounded border border-slate-200 px-3 py-1.5 text-[11px] text-ink-500 hover:bg-slate-50 disabled:opacity-40"
                    >
                      恢复默认
                    </button>
                  </div>
                  <p className="mt-3 text-[10px] text-ink-300">
                    部署默认：{brandDefaults.name} / {brandDefaults.tagline}
                  </p>
                </section>
              )}
            </div>
          )}

          {tab === "令牌" && (
            <div className="space-y-4">
              {!isAdmin && <p className="text-[11px] text-ink-400">仅管理员可管理 API 令牌。</p>}
              {isAdmin && (
                <>
                  <p className="text-[11px] leading-relaxed text-ink-500">
                    管理员自动化令牌：脚本在 <code className="rounded bg-slate-100 px-1 font-mono text-[10px]">Authorization: Bearer</code>{" "}
                    或 <code className="rounded bg-slate-100 px-1 font-mono text-[10px]">X-API-Token</code>{" "}
                    中携带即可调用 <code className="rounded bg-slate-100 px-1 font-mono text-[10px]">/api/*</code>，不占每日问答配额。
                    库里只存哈希，明文只在创建时显示一次；不再使用的令牌请及时撤销。
                  </p>
                  <section>
                    <h3 className="text-[11px] font-medium text-ink-600">创建令牌</h3>
                    <div className="mt-2 flex flex-wrap gap-2">
                      <input
                        value={tokenName}
                        onChange={(event) => setTokenName(event.target.value)}
                        placeholder="用途，例如：日报脚本"
                        maxLength={60}
                        className="min-w-[160px] flex-1 rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                      />
                      <select
                        value={tokenDays}
                        onChange={(event) => setTokenDays(event.target.value)}
                        className="rounded border border-slate-200 px-2 py-1.5 text-[11px]"
                      >
                        <option value="30">30 天有效</option>
                        <option value="90">90 天有效</option>
                        <option value="365">365 天有效</option>
                        <option value="0">永久有效</option>
                      </select>
                      <button
                        type="button"
                        onClick={() => void createToken()}
                        className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white"
                      >
                        创建令牌
                      </button>
                    </div>
                    {newToken && (
                      <div className="mt-2 rounded border border-amber-200 bg-amber-50 px-3 py-2">
                        <p className="text-[10px] text-amber-700">
                          请立即复制。关闭设置或刷新后无法再次查看完整令牌：
                        </p>
                        <div className="mt-1.5 flex items-start gap-2">
                          <code className="min-w-0 flex-1 break-all rounded bg-white px-2 py-1 font-mono text-[10px] text-ink-700">
                            {newToken}
                          </code>
                          <button
                            type="button"
                            onClick={() => void copyNewToken()}
                            className="shrink-0 rounded bg-amber-600 px-2.5 py-1 text-[10px] text-white"
                          >
                            复制
                          </button>
                        </div>
                      </div>
                    )}
                  </section>
                  <section>
                    <h3 className="text-[11px] font-medium text-ink-600">已创建令牌</h3>
                    <ul className="mt-2 divide-y divide-slate-100">
                      {tokens.map((token) => (
                        <li key={token.id} className="flex flex-wrap items-center gap-2 py-2">
                          <span className="min-w-0 flex-1 truncate text-[12px] text-ink-700">
                            {token.name}
                          </span>
                          <code className="rounded bg-slate-50 px-1.5 py-0.5 font-mono text-[10px] text-ink-400">
                            {token.prefix}…
                          </code>
                          <span
                            className={
                              token.active
                                ? "rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-600"
                                : "rounded bg-red-50 px-1.5 py-0.5 text-[10px] text-red-500"
                            }
                          >
                            {token.active
                              ? token.expires_at === 0
                                ? "永久"
                                : `${new Date(token.expires_at * 1000).toLocaleDateString("zh-CN")} 到期`
                              : "已过期"}
                          </span>
                          <span className="text-[10px] text-ink-300">
                            {token.last_used_at
                              ? `最近使用 ${new Date(token.last_used_at * 1000).toLocaleString("zh-CN", {
                                  month: "2-digit",
                                  day: "2-digit",
                                  hour: "2-digit",
                                  minute: "2-digit",
                                })}`
                              : "尚未使用"}
                          </span>
                          <button
                            type="button"
                            onClick={() => void revokeToken(token.id, token.name)}
                            className="text-[10px] text-ink-300 hover:text-red-500"
                          >
                            撤销
                          </button>
                        </li>
                      ))}
                      {tokens.length === 0 && (
                        <p className="py-1 text-[11px] text-ink-300">暂无令牌。</p>
                      )}
                    </ul>
                  </section>
                </>
              )}
            </div>
          )}

          {tab === "反馈" && (
            <div className="space-y-3">
              {!isAdmin && <p className="text-[11px] text-ink-400">仅管理员可查看回答反馈。</p>}
              {isAdmin && (
                <>
                  <p className="text-[10px] text-ink-400">
                    来自回答下方的「有帮助 / 没帮助」按钮；累计有帮助 {feedbackCounts.up} 条、没帮助{" "}
                    {feedbackCounts.down} 条，当前筛选命中 {feedbackTotal} 条。反馈保存在 SQLite 并随备份走。
                  </p>
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      value={feedbackQuery}
                      onChange={(event) => setFeedbackQuery(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") void loadFeedback(0);
                      }}
                      placeholder="搜索问题 / 回答 / 备注"
                      className="min-w-[160px] flex-1 rounded border border-slate-200 px-2 py-1.5 text-[11px] outline-none focus:border-accent-400"
                    />
                    <select
                      value={feedbackVerdict}
                      onChange={(event) => setFeedbackVerdict(event.target.value)}
                      className="rounded border border-slate-200 px-2 py-1.5 text-[11px]"
                    >
                      <option value="">全部反馈</option>
                      <option value="up">有帮助</option>
                      <option value="down">没帮助</option>
                    </select>
                    <button
                      type="button"
                      onClick={() => void loadFeedback(0)}
                      className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white"
                    >
                      筛选
                    </button>
                    <a
                      href={api.feedbackExportUrl({ q: feedbackQuery, verdict: feedbackVerdict })}
                      className="rounded border border-slate-200 px-3 py-1.5 text-[11px] text-ink-600 hover:bg-slate-50"
                    >
                      导出 CSV
                    </a>
                  </div>
                  <div className="flex items-center justify-between text-[10px] text-ink-400">
                    <span>
                      {feedback.length > 0
                        ? `第 ${feedbackOffset + 1}–${feedbackOffset + feedback.length} 条 / 共 ${feedbackTotal} 条`
                        : "暂无反馈"}
                    </span>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={feedbackOffset <= 0}
                        onClick={() => void loadFeedback(Math.max(0, feedbackOffset - 50))}
                        className="rounded border border-slate-200 px-2 py-0.5 disabled:opacity-40"
                      >
                        上一页
                      </button>
                      <button
                        type="button"
                        disabled={feedbackOffset + 50 >= feedbackTotal}
                        onClick={() => void loadFeedback(feedbackOffset + 50)}
                        className="rounded border border-slate-200 px-2 py-0.5 disabled:opacity-40"
                      >
                        下一页
                      </button>
                    </div>
                  </div>
                  <ul className="space-y-2">
                    {feedback.map((item) => (
                      <li key={item.id} className="rounded border border-slate-100 bg-slate-50/60 px-3 py-2">
                        <div className="flex flex-wrap items-center gap-2 text-[10px] text-ink-400">
                          <span
                            className={
                              item.verdict === "up"
                                ? "rounded bg-emerald-50 px-1.5 py-0.5 text-emerald-600"
                                : "rounded bg-red-50 px-1.5 py-0.5 text-red-500"
                            }
                          >
                            {item.verdict === "up" ? "有帮助" : "没帮助"}
                          </span>
                          <span className="font-mono">
                            {new Date(item.at * 1000).toLocaleString("zh-CN", {
                              month: "2-digit",
                              day: "2-digit",
                              hour: "2-digit",
                              minute: "2-digit",
                            })}
                          </span>
                          {item.mode && <span>模式 {item.mode}</span>}
                          {item.workspace_id && <span>工作区 {item.workspace_id}</span>}
                        </div>
                        <p className="mt-1.5 text-[12px] font-medium text-ink-700">
                          {item.question.length > 200
                            ? `${item.question.slice(0, 200)}…`
                            : item.question}
                        </p>
                        <p className="mt-1 break-words text-[11px] leading-relaxed text-ink-500">
                          {item.answer_excerpt.length > 360
                            ? `${item.answer_excerpt.slice(0, 360)}…`
                            : item.answer_excerpt}
                        </p>
                        {item.note && (
                          <p className="mt-1.5 rounded bg-amber-50 px-2 py-1 text-[11px] text-amber-700">
                            反馈备注：{item.note}
                          </p>
                        )}
                      </li>
                    ))}
                    {feedback.length === 0 && (
                      <p className="text-[11px] text-ink-300">暂无反馈。</p>
                    )}
                  </ul>
                </>
              )}
            </div>
          )}

          {tab === "审计" && (
            <div className="space-y-3">
              {!isAdmin && <p className="text-[11px] text-ink-400">仅管理员可查看审计日志。</p>}
              {isAdmin && (
                <>
                  <div className="flex flex-wrap items-center gap-2">
                    <input
                      value={auditQuery}
                      onChange={(event) => setAuditQuery(event.target.value)}
                      onKeyDown={(event) => {
                        if (event.key === "Enter") void loadAudit(0);
                      }}
                      placeholder="搜索动作 / 对象 / 详情"
                      className="min-w-[160px] flex-1 rounded border border-slate-200 px-2 py-1.5 text-[11px] outline-none focus:border-accent-400"
                    />
                    <select
                      value={auditAction}
                      onChange={(event) => setAuditAction(event.target.value)}
                      className="max-w-[150px] rounded border border-slate-200 px-2 py-1.5 text-[11px]"
                    >
                      <option value="">全部动作</option>
                      {auditActions.map((action) => (
                        <option key={action} value={action}>
                          {ACTION_LABEL[action] ?? action}
                        </option>
                      ))}
                    </select>
                    <button
                      type="button"
                      onClick={() => void loadAudit(0)}
                      className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white"
                    >
                      筛选
                    </button>
                    <a
                      href={api.auditExportUrl({ q: auditQuery, action: auditAction })}
                      className="rounded border border-slate-200 px-3 py-1.5 text-[11px] text-ink-600 hover:bg-slate-50"
                    >
                      导出 CSV
                    </a>
                  </div>
                  <div className="flex items-center justify-between text-[10px] text-ink-400">
                    <span>
                      共 {auditTotal} 条
                      {audit.length > 0
                        ? `，当前显示第 ${auditOffset + 1}–${auditOffset + audit.length} 条`
                        : ""}
                    </span>
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={auditOffset <= 0}
                        onClick={() => void loadAudit(Math.max(0, auditOffset - 150))}
                        className="rounded border border-slate-200 px-2 py-0.5 disabled:opacity-40"
                      >
                        上一页
                      </button>
                      <button
                        type="button"
                        disabled={auditOffset + 150 >= auditTotal}
                        onClick={() => void loadAudit(auditOffset + 150)}
                        className="rounded border border-slate-200 px-2 py-0.5 disabled:opacity-40"
                      >
                        下一页
                      </button>
                    </div>
                  </div>
                  <ul className="space-y-1">
                    {audit.map((entry, index) => (
                      <li key={`${entry.at}-${index}`} className="flex gap-2 text-[11px]">
                        <span className="shrink-0 font-mono text-[10px] text-ink-300">
                          {new Date(entry.at * 1000).toLocaleString("zh-CN", {
                            month: "2-digit",
                            day: "2-digit",
                            hour: "2-digit",
                            minute: "2-digit",
                          })}
                        </span>
                        <span className="shrink-0 text-ink-600">
                          {ACTION_LABEL[entry.action] ?? entry.action}
                        </span>
                        <span className="min-w-0 truncate text-ink-400">
                          {entry.target}
                          {entry.detail ? ` · ${entry.detail}` : ""}
                        </span>
                      </li>
                    ))}
                    {audit.length === 0 && <p className="text-[11px] text-ink-300">暂无记录。</p>}
                  </ul>
                </>
              )}
            </div>
          )}

          {tab === "模型" && (
            <div className="space-y-4">
              {!isAdmin ? (
                <p className="text-[11px] text-ink-400">仅管理员可修改模型配置。</p>
              ) : llm ? (
                <section>
                  <h3 className="text-[11px] font-medium text-ink-600">在线模型（OpenAI 兼容）</h3>
                  <p className="mt-1 text-[10px] leading-relaxed text-ink-400">
                    只改对话、Agent、任务与重排使用的模型端点；保存后立即生效，不用重启。
                    嵌入模型仍由部署环境变量决定，换嵌入模型需要重启并重建索引。
                  </p>
                  <div className="mt-2 rounded border border-slate-100 bg-slate-50 px-3 py-2 text-[11px] text-ink-600">
                    {llm.configured
                      ? `当前生效：在线模型 ${llm.model}`
                      : "当前生效：离线提取模式（未配置 API Key）"}
                    <span className="ml-1 text-[10px] text-ink-400">
                      Key：{llm.has_api_key ? llm.api_key_masked : "未配置"}
                      {llm.key_source === "database"
                        ? "（后台保存）"
                        : llm.key_source === "env"
                        ? "（环境变量）"
                        : ""}
                    </span>
                  </div>
                  <label className="mt-3 block text-[11px] font-medium text-ink-600">
                    Base URL
                    <input
                      value={llmBaseUrl}
                      onChange={(event) => setLlmBaseUrl(event.target.value)}
                      maxLength={llm.max_base_url}
                      placeholder="https://api.openai.com/v1"
                      className="mt-1 w-full rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                    />
                  </label>
                  <label className="mt-3 block text-[11px] font-medium text-ink-600">
                    模型名称
                    <input
                      value={llmModel}
                      onChange={(event) => setLlmModel(event.target.value)}
                      maxLength={llm.max_model}
                      placeholder="例如：gpt-4o-mini / deepseek-chat"
                      className="mt-1 w-full rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                    />
                  </label>
                  <label className="mt-3 block text-[11px] font-medium text-ink-600">
                    API Key
                    <input
                      type="password"
                      value={llmApiKey}
                      onChange={(event) => setLlmApiKey(event.target.value)}
                      autoComplete="new-password"
                      placeholder={`留空保持不变（当前：${llm.has_api_key ? llm.api_key_masked : "未配置"}）`}
                      className="mt-1 w-full rounded border border-slate-200 px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
                    />
                  </label>
                  <div className="mt-3 flex items-center gap-2">
                    <button
                      type="button"
                      disabled={llmBusy}
                      onClick={() => void saveLlm()}
                      className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white disabled:opacity-40"
                    >
                      {llmBusy ? "保存中…" : "保存并生效"}
                    </button>
                    <button
                      type="button"
                      disabled={llmTestBusy || llmBusy}
                      onClick={() => void testLlm()}
                      className="rounded border border-slate-300 px-3 py-1.5 text-[11px] text-ink-600 hover:bg-slate-50 disabled:opacity-40"
                    >
                      {llmTestBusy ? "测试中…" : "测试连接"}
                    </button>
                    <button
                      type="button"
                      disabled={llmBusy}
                      onClick={() => void resetLlm()}
                      className="rounded border border-slate-200 px-3 py-1.5 text-[11px] text-ink-500 hover:bg-slate-50 disabled:opacity-40"
                    >
                      恢复部署默认
                    </button>
                  </div>
                  {llmTest && (
                    <div
                      className={[
                        "mt-2 rounded px-3 py-2 text-[10px] leading-relaxed",
                        llmTest.ok
                          ? "bg-emerald-50 text-emerald-700"
                          : "bg-red-50 text-red-600",
                      ].join(" ")}
                    >
                      {llmTest.ok
                        ? `连接成功 · ${llmTest.latency_ms} ms · ${llmTest.model} · 返回：${llmTest.reply_preview || "（空）"}`
                        : `连接失败${llmTest.latency_ms ? ` · ${llmTest.latency_ms} ms` : ""}：${llmTest.error}`}
                    </div>
                  )}
                  <p className="mt-2 text-[10px] leading-relaxed text-ink-400">
                    「测试连接」用当前表单里的 Base URL / 模型发起一次最小请求；API Key 留空则用已保存的 Key，测试不会保存任何改动。
                  </p>
                  <p className="mt-3 text-[10px] leading-relaxed text-ink-400">
                    部署默认：{llm.default_base_url} / {llm.default_model} /{" "}
                    {llm.default_has_api_key ? "已配置 Key" : "无 Key（离线模式）"}。
                    API Key 只写不读，明文保存在本机 SQLite 并随备份走，页面只显示掩码。
                  </p>
                  <p className="mt-1 text-[10px] leading-relaxed text-ink-300">
                    嵌入模型：{llm.embedding_model || "未配置（本地 / 哈希嵌入）"}，当前
                    {llm.live_embedding ? "走 API" : "走本地或哈希嵌入"}；该项只读，由环境变量控制。
                  </p>
                </section>
              ) : (
                <p className="text-[11px] text-ink-400">正在读取模型配置…</p>
              )}
            </div>
          )}

          {tab === "验收" && (
            <div className="space-y-4">
              {!isAdmin ? (
                <p className="text-[11px] text-ink-400">仅管理员可运行验收自检。</p>
              ) : acceptance ? (
                <>
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={[
                        "rounded px-2 py-1 text-[11px] font-medium",
                        acceptance.overall === "fail"
                          ? "bg-red-50 text-red-600"
                          : acceptance.overall === "pass_with_warnings"
                          ? "bg-amber-50 text-amber-700"
                          : "bg-emerald-50 text-emerald-700",
                      ].join(" ")}
                    >
                      验收结论：
                      {acceptance.overall === "fail"
                        ? "未通过"
                        : acceptance.overall === "pass_with_warnings"
                        ? "通过（有警告）"
                        : "通过"}
                    </span>
                    <span className="text-[10px] text-ink-300">
                      生成于 {acceptance.generated_at_text}
                    </span>
                    <button
                      type="button"
                      disabled={acceptanceBusy}
                      onClick={() => void refreshAcceptance()}
                      className="ml-auto rounded border border-slate-200 px-2 py-1 text-[10px] text-ink-500 hover:bg-slate-50 disabled:opacity-40"
                    >
                      {acceptanceBusy ? "自检中…" : "刷新自检"}
                    </button>
                    <a
                      href="/api/admin/acceptance/report"
                      className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white"
                    >
                      下载验收报告
                    </a>
                    <a
                      href={handoverHref}
                      className="rounded border border-slate-300 px-3 py-1.5 text-[11px] text-ink-600 hover:bg-slate-50"
                    >
                      下载交付归档包
                    </a>
                  </div>
                  <p className="text-[10px] leading-relaxed text-ink-400">
                    报告只读取本机状态，不包含 API Key、密码或文档正文；下载会写入审计日志。
                    「交付归档包」是一个 zip：交付验收确认单、验收报告、系统信息、工作区清单、审计记录、检索自测记录和交付说明，
                    建议交付前刷新自检后下载，随验收单一起归档。
                  </p>
                  <div className="rounded border border-slate-200 bg-slate-50/60 p-2.5">
                    <h3 className="text-[11px] font-medium text-ink-600">交付验收确认单信息（可选，填入后随归档包生成）</h3>
                    <div className="mt-2 grid gap-2 sm:grid-cols-2">
                      <label className="flex items-center gap-1.5 text-[10px] text-ink-500">
                        <span className="w-14 shrink-0">客户名称</span>
                        <input
                          value={handoverCustomer}
                          onChange={(event) => setHandoverCustomer(event.target.value)}
                          maxLength={100}
                          placeholder="例如：某某贸易有限公司"
                          className="min-w-0 flex-1 rounded border border-slate-200 bg-white px-1.5 py-1 text-[11px] outline-none focus:border-accent-400"
                        />
                      </label>
                      <label className="flex items-center gap-1.5 text-[10px] text-ink-500">
                        <span className="w-14 shrink-0">交付版本</span>
                        <input
                          value={handoverSku}
                          onChange={(event) => setHandoverSku(event.target.value)}
                          maxLength={100}
                          placeholder="例如：B 标准远程交付版"
                          className="min-w-0 flex-1 rounded border border-slate-200 bg-white px-1.5 py-1 text-[11px] outline-none focus:border-accent-400"
                        />
                      </label>
                      <label className="flex items-center gap-1.5 text-[10px] text-ink-500">
                        <span className="w-14 shrink-0">对接人</span>
                        <input
                          value={handoverContact}
                          onChange={(event) => setHandoverContact(event.target.value)}
                          maxLength={100}
                          placeholder="客户对接人姓名/职务"
                          className="min-w-0 flex-1 rounded border border-slate-200 bg-white px-1.5 py-1 text-[11px] outline-none focus:border-accent-400"
                        />
                      </label>
                      <label className="flex items-center gap-1.5 text-[10px] text-ink-500">
                        <span className="w-14 shrink-0">交付日期</span>
                        <input
                          type="date"
                          value={handoverDate}
                          onChange={(event) => setHandoverDate(event.target.value)}
                          className="min-w-0 flex-1 rounded border border-slate-200 bg-white px-1.5 py-1 text-[11px] outline-none focus:border-accent-400"
                        />
                      </label>
                    </div>
                    <p className="mt-1.5 text-[10px] text-ink-400">
                      留空则使用当天日期或「（待填写）」；点击上方「下载交付归档包」即可带上这些信息生成《交付验收确认单.md》并打印签字。
                    </p>
                  </div>
                  <div className="grid grid-cols-2 gap-2 text-[11px] sm:grid-cols-4">
                    <div className="rounded border border-slate-100 bg-slate-50 px-2 py-1.5">
                      <div className="text-[10px] text-ink-400">知识库</div>
                      <div className="font-medium text-ink-800">{acceptance.counts.workspaces}</div>
                    </div>
                    <div className="rounded border border-slate-100 bg-slate-50 px-2 py-1.5">
                      <div className="text-[10px] text-ink-400">文档 / 片段</div>
                      <div className="font-medium text-ink-800">
                        {acceptance.counts.documents} / {acceptance.counts.chunks}
                      </div>
                    </div>
                    <div className="rounded border border-slate-100 bg-slate-50 px-2 py-1.5">
                      <div className="text-[10px] text-ink-400">用户</div>
                      <div className="font-medium text-ink-800">{acceptance.counts.users}</div>
                    </div>
                    <div className="rounded border border-slate-100 bg-slate-50 px-2 py-1.5">
                      <div className="text-[10px] text-ink-400">服务器备份</div>
                      <div className="font-medium text-ink-800">{acceptance.backup.count}</div>
                    </div>
                  </div>
                  <section>
                    <h3 className="text-[11px] font-medium text-ink-600">检查项</h3>
                    <ul className="mt-2 space-y-2">
                      {acceptance.checks.map((item) => (
                        <li key={item.key} className="flex gap-2 text-[11px]">
                          <span
                            className={[
                              "mt-0.5 h-1.5 w-1.5 shrink-0 rounded-full",
                              item.status === "fail"
                                ? "bg-red-500"
                                : item.status === "warn"
                                ? "bg-amber-500"
                                : "bg-emerald-500",
                            ].join(" ")}
                          />
                          <div className="min-w-0">
                            <span className="font-medium text-ink-700">{item.label}</span>
                            <span
                              className={[
                                "ml-1 text-[10px]",
                                item.status === "fail"
                                  ? "text-red-600"
                                  : item.status === "warn"
                                  ? "text-amber-700"
                                  : "text-emerald-700",
                              ].join(" ")}
                            >
                              {item.status === "fail" ? "未通过" : item.status === "warn" ? "警告" : "通过"}
                            </span>
                            <p className="mt-0.5 break-words text-[10px] leading-relaxed text-ink-400">
                              {item.detail}
                            </p>
                          </div>
                        </li>
                      ))}
                    </ul>
                  </section>
                  <p className="text-[10px] leading-relaxed text-ink-300">
                    品牌：{acceptance.brand.name} · 数据库 v{acceptance.system.schema_version} · 模型：
                    {acceptance.system.model}
                  </p>
                  <section className="border-t border-slate-100 pt-4">
                    <h3 className="text-[11px] font-medium text-ink-600">检索命中自测</h3>
                    <p className="mt-1 text-[10px] leading-relaxed text-ink-400">
                      从选定知识库检索每条问题的前 6 段，检查是否包含「期望关键词」；只测检索，不调用大模型，不产生配额消耗。
                      每行一条，最多 30 条；每次结果自动保存，刷新后显示最近一次，交付归档包里也会带上记录。
                    </p>
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <select
                        value={checkWsId}
                        onChange={(event) => {
                          setCheckWsId(event.target.value);
                          setCheckResult(null);
                          void loadRetrievalHistory(event.target.value);
                        }}
                        className="rounded border border-slate-200 px-2 py-1.5 text-[11px] text-ink-600 outline-none focus:border-accent-400"
                      >
                        {workspaces.map((ws) => (
                          <option key={ws.id} value={ws.id}>
                            {ws.name}（{ws.documents} 篇）
                          </option>
                        ))}
                      </select>
                      <button
                        type="button"
                        onClick={fillDemoCheckCases}
                        className="rounded border border-slate-200 px-2 py-1 text-[10px] text-ink-500 hover:bg-slate-50"
                      >
                        填入演示问题
                      </button>
                    </div>
                    <textarea
                      value={checkCases}
                      onChange={(event) => setCheckCases(event.target.value)}
                      rows={4}
                      placeholder={"员工入职满一年有几天年假？ | 5 天\n经理出差去上海住宿标准是多少？ | 450 元"}
                      className="mt-2 w-full rounded border border-slate-200 px-2 py-1.5 font-mono text-[11px] leading-relaxed outline-none focus:border-accent-400"
                    />
                    <div className="mt-2 flex items-center gap-2">
                      <button
                        type="button"
                        disabled={checkBusy || workspaces.length === 0}
                        onClick={() => void runRetrievalCheck()}
                        className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white disabled:opacity-40"
                      >
                        {checkBusy ? "检索中…" : "运行检索自测"}
                      </button>
                      {checkResult && (
                        <span
                          className={[
                            "text-[11px] font-medium",
                            checkResult.failed === 0 ? "text-emerald-700" : "text-amber-700",
                          ].join(" ")}
                        >
                          {checkResult.workspace_name}：{checkResult.passed}/{checkResult.total} 命中 ·{" "}
                          {checkResult.elapsed_ms} ms
                          {checkResult.created_at_text ? ` · ${checkResult.created_at_text}` : ""}
                        </span>
                      )}
                    </div>
                    {checkResult && (
                      <ul className="mt-2 space-y-2">
                        {checkResult.items.map((item, index) => (
                          <li
                            key={`${index}-${item.question}`}
                            className="rounded border border-slate-100 bg-slate-50 px-2 py-1.5 text-[10px]"
                          >
                            <div className="flex gap-2">
                              <span
                                className={[
                                  "shrink-0 font-medium",
                                  item.passed ? "text-emerald-700" : "text-amber-700",
                                ].join(" ")}
                              >
                                {item.passed ? `命中 · 第 ${item.rank} 名` : "未命中"}
                              </span>
                              <span className="min-w-0 flex-1 text-ink-600">{item.question}</span>
                              <span className="shrink-0 text-ink-300">{item.elapsed_ms} ms</span>
                            </div>
                            <div className="mt-1 break-words text-ink-400">
                              期望「{item.expected}」· 首条：{item.top_title || "无"}
                              {item.top_preview ? ` — ${item.top_preview}` : ""}
                              {item.error ? ` · 错误：${item.error}` : ""}
                            </div>
                          </li>
                        ))}
                      </ul>
                    )}
                  </section>
                </>
              ) : (
                <p className="text-[11px] text-ink-400">正在生成验收自检…</p>
              )}
            </div>
          )}

          {tab === "演示" && (
            <div className="space-y-4">
              {!isAdmin ? (
                <p className="text-[11px] text-ink-400">仅管理员可创建演示知识库。</p>
              ) : (
                <>
                  <p className="text-[11px] leading-relaxed text-ink-500">
                    一键创建内置的「演示知识库」，里面有三篇样例制度文档：员工手册、差旅报销制度、IT
                    安全规范。用于给渠道客户做 3 分钟演示，不影响现有知识库；重复点击不会重复入库。
                  </p>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      disabled={demoBusy}
                      onClick={() => void seedDemoWorkspace()}
                      className="rounded bg-ink-900 px-3 py-1.5 text-[11px] text-white disabled:opacity-40"
                    >
                      {demoBusy ? "创建中…" : demo ? "补齐演示文档" : "一键创建演示知识库"}
                    </button>
                    {demo && (
                      <span className="text-[10px] text-ink-400">
                        当前：{demo.workspace_name} · {demo.documents.length} 篇文档
                      </span>
                    )}
                  </div>
                  {demo && (
                    <>
                      <section>
                        <h3 className="text-[11px] font-medium text-ink-600">演示文档</h3>
                        <ul className="mt-1.5 space-y-1 text-[11px] text-ink-500">
                          {demo.documents.map((doc) => (
                            <li key={doc.id}>
                              {doc.title} · {doc.chunks} 段
                            </li>
                          ))}
                        </ul>
                      </section>
                      <section>
                        <h3 className="text-[11px] font-medium text-ink-600">建议演示问题</h3>
                        <ol className="mt-1.5 list-decimal space-y-1 pl-4 text-[11px] text-ink-500">
                          {demo.sample_questions.map((question) => (
                            <li key={question}>{question}</li>
                          ))}
                        </ol>
                        <p className="mt-2 text-[10px] leading-relaxed text-ink-400">
                          前三个问题答案在文档里，应当带引用作答；第四个文档没写，应当明确拒答。
                          关闭设置后，在左上角切换到「{demo.workspace_name}」即可开始演示。
                        </p>
                      </section>
                    </>
                  )}
                </>
              )}
            </div>
          )}

          {tab === "备份" && (
            <div className="space-y-3">
              <p className="text-[11px] leading-relaxed text-ink-500">
                备份是一个 zip：里面是完整的 SQLite 数据库和一份清单。恢复时停止服务，把
                <code className="mx-1 rounded bg-slate-100 px-1 font-mono text-[10px]">
                  knowledge_desk.db
                </code>
                放回数据目录覆盖原文件，再启动即可。
              </p>
              {isAdmin ? (
                <>
                  <div className="flex flex-wrap items-center gap-2">
                    <a
                      href="/api/admin/backup"
                      className="inline-block rounded bg-ink-900 px-4 py-2 text-[12px] text-white"
                    >
                      下载当前备份
                    </a>
                    <button
                      type="button"
                      disabled={backupBusy}
                      onClick={() => void createServerBackup()}
                      className="rounded border border-slate-200 px-3 py-2 text-[12px] text-ink-600 hover:bg-slate-50 disabled:opacity-40"
                    >
                      {backupBusy ? "创建中…" : "立即创建服务器备份"}
                    </button>
                    <label className="cursor-pointer rounded border border-slate-200 px-3 py-2 text-[12px] text-ink-600 hover:bg-slate-50">
                      {backupVerifyBusy ? "校验中…" : "校验本地备份 zip"}
                      <input
                        type="file"
                        accept=".zip,application/zip"
                        className="hidden"
                        disabled={backupVerifyBusy}
                        onChange={(event) => void verifyUploadedBackup(event)}
                      />
                    </label>
                  </div>
                  {backupVerifyResult && (
                    <div
                      className={[
                        "rounded border px-3 py-2 text-[11px]",
                        backupVerifyResult.ok
                          ? "border-emerald-200 bg-emerald-50 text-emerald-700"
                          : "border-red-200 bg-red-50 text-red-600",
                      ].join(" ")}
                    >
                      <p className="font-medium">
                        {backupVerifyResult.ok ? "校验通过" : "校验失败"}
                        {backupVerifyResult.name ? ` · ${backupVerifyResult.name}` : ""}
                        {backupVerifyResult.manifest_version
                          ? ` · manifest v${backupVerifyResult.manifest_version}`
                          : ""}
                      </p>
                      {backupVerifyResult.actual && (
                        <p className="mt-1 text-[10px] opacity-80">
                          实际 schema v{backupVerifyResult.actual.schema_version ?? "?"} ·
                          integrity {backupVerifyResult.actual.integrity ?? "?"} ·
                          文档 {backupVerifyResult.actual.counts?.documents ?? "?"} ·
                          分块 {backupVerifyResult.actual.counts?.chunks ?? "?"}
                        </p>
                      )}
                      {backupVerifyResult.warnings.map((warning) => (
                        <p key={warning} className="mt-1 text-amber-700">
                          提示：{warning}
                        </p>
                      ))}
                      {backupVerifyResult.errors.map((error) => (
                        <p key={error} className="mt-1">
                          {error}
                        </p>
                      ))}
                    </div>
                  )}
                  <p className="text-[10px] leading-relaxed text-ink-400">
                    {backupInterval > 0
                      ? `自动备份：每 ${backupInterval} 小时检查一次，最多保留 ${backupKeep} 份，保存在数据目录的 backups/（可用 KD_BACKUP_INTERVAL_HOURS / KD_BACKUP_KEEP 调整）。`
                      : "自动备份已关闭（KD_BACKUP_INTERVAL_HOURS=0）；仍可手动创建或下载备份。"}
                    服务器备份同样只在同一台机器上，重要数据请再拷到另一台机器。
                  </p>
                  <section>
                    <h3 className="text-[11px] font-medium text-ink-600">服务器端备份</h3>
                    <ul className="mt-2 divide-y divide-slate-100">
                      {backups.map((item) => (
                        <li key={item.name} className="flex flex-wrap items-center gap-2 py-2">
                          <span className="min-w-0 flex-1 truncate font-mono text-[11px] text-ink-700">
                            {item.name}
                          </span>
                          <span className="text-[10px] text-ink-400">
                            {(item.size / 1024).toFixed(1)} KB ·{" "}
                            {new Date(item.modified_at * 1000).toLocaleString("zh-CN", {
                              month: "2-digit",
                              day: "2-digit",
                              hour: "2-digit",
                              minute: "2-digit",
                            })}
                          </span>
                          <button
                            type="button"
                            disabled={backupVerifyBusy}
                            onClick={() => void verifyServerBackup(item.name)}
                            className="text-[10px] text-accent-600 hover:underline disabled:opacity-40"
                          >
                            校验
                          </button>
                          <a
                            href={`/api/admin/backups/${encodeURIComponent(item.name)}`}
                            className="text-[10px] text-accent-600 hover:underline"
                          >
                            下载
                          </a>
                          <button
                            type="button"
                            onClick={() => void removeServerBackup(item.name)}
                            className="text-[10px] text-ink-300 hover:text-red-500"
                          >
                            删除
                          </button>
                        </li>
                      ))}
                      {backups.length === 0 && (
                        <p className="py-1 text-[11px] text-ink-300">暂无服务器端备份。</p>
                      )}
                    </ul>
                  </section>
                </>
              ) : (
                <p className="text-[11px] text-ink-400">仅管理员可导出备份。</p>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}