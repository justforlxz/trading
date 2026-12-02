/**
 * 设置页「通知规则」区块（屏幕 A）：自动阈值 + 全局规则模板表。
 *
 * 规则存服务端、整份 `PUT /api/notify-rules`；这里的每个动作只算出一份新文档就提交，
 * 不保留本地副本——两份状态迟早会不一致。阈值、等价幅度与就绪状态全部来自
 * `/api/notify-rules/status`，页面不自己再算一遍 ATR。
 */

import { useEffect, useState } from "react";

import { Button } from "../../components/ui/button";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "../../components/ui/card";
import { RuleDialog } from "../../components/notify-rules/rule-dialog";
import {
  fetchNotifyRules,
  fetchNotifyRuleStatus,
  updateNotifyRules,
  type NotifyRuleStatusResponse,
} from "../../lib/api";
import {
  EMPTY_DOCUMENT,
  atrStateText,
  channelText,
  defaultDraft,
  directionLabel,
  draftFromTemplate,
  kindLabel,
  thresholdEquivalent,
  thresholdStateText,
  withEditedRule,
  withNewRule,
  withTemplateEnabled,
  withoutTemplate,
  type NotifyRulesDocument,
  type RuleDraft,
} from "../../lib/notify-rules";
import { cn } from "../../lib/utils";

const INPUT_CLASS =
  "h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring";

const BADGE_OK =
  "rounded-full border border-emerald-600/40 bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-400";
const BADGE_WARN =
  "rounded-full border border-amber-600/40 bg-amber-500/10 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-400";
const BADGE_NEUTRAL =
  "rounded-full border border-border px-2 py-0.5 text-[11px] font-medium text-muted-foreground";

function messageOf(reason: unknown, fallback: string): string {
  return reason instanceof Error ? reason.message : fallback;
}

export type NotifyRulesViewProps = {
  document: NotifyRulesDocument;
  status: NotifyRuleStatusResponse | null;
  atrPeriod: string;
  atrMultiple: string;
  autoThreshold: boolean;
  busy: boolean;
  error: string | null;
  notice: string | null;
  onAdd: () => void;
  onEdit: (templateId: string) => void;
  onToggle: (templateId: string, enabled: boolean) => void;
  onRemove: (templateId: string) => void;
  onAtrPeriodChange: (value: string) => void;
  onAtrMultipleChange: (value: string) => void;
  onAutoThresholdChange: (value: boolean) => void;
  onSaveThresholds: () => void;
};

/** 纯展示：测试直接渲染它，不依赖网络。 */
export function NotifyRulesView({
  document,
  status,
  atrPeriod,
  atrMultiple,
  autoThreshold,
  busy,
  error,
  notice,
  onAdd,
  onEdit,
  onToggle,
  onRemove,
  onAtrPeriodChange,
  onAtrMultipleChange,
  onAutoThresholdChange,
  onSaveThresholds,
}: NotifyRulesViewProps) {
  const period = Number(atrPeriod) || 20;
  return (
    <>
      <Card data-section="notify-rules">
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle>自动阈值</CardTitle>
              <CardDescription>
                阈值 = 倍数 × ATR{period}，各标的各算各的，不用手工维护。
              </CardDescription>
            </div>
            <label className="inline-flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={autoThreshold}
                onChange={(event) => onAutoThresholdChange(event.target.checked)}
              />
              <span>启用</span>
            </label>
          </div>
        </CardHeader>
        <CardContent className="grid gap-3">
          <div className="flex flex-wrap items-end gap-3">
            <label className="flex flex-col gap-1.5">
              <span className="text-xs text-muted-foreground">ATR 周期（日）</span>
              <input
                className={cn(INPUT_CLASS, "w-32 font-mono tabular-nums")}
                inputMode="numeric"
                value={atrPeriod}
                onChange={(event) => onAtrPeriodChange(event.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1.5">
              <span className="text-xs text-muted-foreground">默认倍数</span>
              <input
                className={cn(INPUT_CLASS, "w-32 font-mono tabular-nums")}
                inputMode="decimal"
                value={atrMultiple}
                onChange={(event) => onAtrMultipleChange(event.target.value)}
              />
            </label>
            <Button type="button" size="sm" variant="outline" onClick={onSaveThresholds} disabled={busy}>
              {busy ? "保存中…" : "保存阈值参数"}
            </Button>
            {notice ? (
              <span className="pb-2 text-xs text-emerald-600 dark:text-emerald-400">{notice}</span>
            ) : null}
            {error ? (
              <span role="alert" className="pb-2 text-xs text-destructive">
                {error}
              </span>
            ) : null}
          </div>

          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="border-b text-xs text-muted-foreground">
                <tr>
                  <th className="py-2 text-left font-medium">标的</th>
                  <th className="py-2 text-right font-medium">最新收盘</th>
                  <th className="py-2 text-right font-medium">ATR{period}</th>
                  <th className="py-2 text-right font-medium">ATR{period} 占比</th>
                  <th className="py-2 text-right font-medium">
                    {document.atr_multiple}× 等价幅度
                  </th>
                  <th className="py-2 text-right font-medium">数据</th>
                </tr>
              </thead>
              <tbody>
                {(status?.instruments ?? []).length === 0 ? (
                  <tr>
                    <td className="py-3 text-sm text-muted-foreground" colSpan={6}>
                      自选里还没有标的。
                    </td>
                  </tr>
                ) : (
                  (status?.instruments ?? []).map((row) => (
                    <tr
                      key={row.inst_id}
                      className="border-b last:border-0"
                      data-atr-state={row.state}
                    >
                      <td className="py-3">{row.inst_id}</td>
                      <td className="py-3 text-right font-mono tabular-nums">
                        {row.last_close ?? "—"}
                      </td>
                      <td className="py-3 text-right font-mono tabular-nums">{row.atr ?? "—"}</td>
                      <td className="py-3 text-right font-mono tabular-nums">
                        {row.atr_pct ? `${row.atr_pct}%` : "—"}
                      </td>
                      <td className="py-3 text-right font-mono font-medium tabular-nums">
                        {row.equivalent_pct ? `${row.equivalent_pct}%` : "—"}
                      </td>
                      <td className="py-3 text-right">
                        <span className={row.state === "ok" ? BADGE_OK : BADGE_WARN}>
                          {atrStateText(row.state)}
                        </span>
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
          <p className="text-[11px] text-muted-foreground">
            没有已收盘日线的标的算不出自动阈值，只能用手动百分比；上面标黄的就需要手动填，
            它们不影响其它标的的判定。
          </p>
          {document.auto_threshold ? null : (
            <p className="text-[11px] text-amber-700 dark:text-amber-400">
              自动阈值已关闭：`atr` 模式的规则不再判定，只保留手动百分比的规则。上表的 ATR
              与等价幅度仍按已收盘日线给出，供参考。
            </p>
          )}
        </CardContent>
      </Card>

      <Card data-section="notify-rule-templates">
        <CardHeader className="pb-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <CardTitle>全局规则模板</CardTitle>
              <CardDescription>
                对全部自选生效；单个标的可在详情页覆盖阈值、周期或渠道。
              </CardDescription>
            </div>
            <Button type="button" size="sm" onClick={onAdd}>
              添加规则
            </Button>
          </div>
        </CardHeader>
        <CardContent>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="border-b text-xs text-muted-foreground">
                <tr>
                  <th className="py-2 text-left font-medium">规则</th>
                  <th className="py-2 text-left font-medium">周期</th>
                  <th className="py-2 text-left font-medium">阈值</th>
                  <th className="py-2 text-left font-medium">渠道</th>
                  <th className="py-2 text-right font-medium">冷却</th>
                  <th className="py-2 text-right font-medium">操作</th>
                </tr>
              </thead>
              <tbody>
                {document.templates.length === 0 ? (
                  <tr>
                    <td className="py-3 text-sm text-muted-foreground" colSpan={6}>
                      还没有全局规则。点「添加规则」建一条。
                    </td>
                  </tr>
                ) : (
                  document.templates.map((template) => {
                    const rows = (status?.rules ?? []).filter(
                      (row) => row.template_id === template.id && row.source !== "override",
                    );
                    const sample = rows[0];
                    const equivalent = sample ? thresholdEquivalent(sample) : null;
                    const thresholdState =
                      template.threshold_mode === "atr" && rows.length > 0
                        ? (thresholdStateText(rows[0].threshold_state) ?? null)
                        : null;
                    return (
                      <tr
                        key={template.id}
                        className={cn(
                          "border-b last:border-0",
                          template.enabled ? "hover:bg-accent/40" : "opacity-60",
                        )}
                        data-template-state={template.enabled ? "enabled" : "paused"}
                      >
                        <td className="py-3">
                          <span className="font-medium">{kindLabel(template.kind)}</span>
                          <span className="ml-1 text-[11px] text-muted-foreground">
                            {directionLabel(template.direction)}
                          </span>
                          {template.enabled ? null : (
                            <span className={cn(BADGE_NEUTRAL, "ml-2")}>已暂停</span>
                          )}
                        </td>
                        <td className="py-3 font-mono tabular-nums">{template.period}</td>
                        <td className="py-3">
                          <span className="font-mono tabular-nums">
                            {template.threshold_mode === "atr"
                              ? `${template.atr_multiple ?? "1.5"} × ATR${period}`
                              : `${template.absolute ?? "—"}%`}
                          </span>
                          {equivalent ? (
                            <span className="ml-1 text-[11px] text-muted-foreground">
                              {equivalent}
                            </span>
                          ) : null}
                          {thresholdState ? (
                            <span className={cn(BADGE_WARN, "ml-2")}>{thresholdState}</span>
                          ) : null}
                        </td>
                        <td className="py-3 text-xs">{channelText(template.channels)}</td>
                        <td className="py-3 text-right font-mono tabular-nums">
                          {template.cooldown_minutes} 分
                        </td>
                        <td className="py-3 text-right">
                          <span className="inline-flex items-center gap-1">
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              onClick={() => onEdit(template.id)}
                            >
                              编辑
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              onClick={() => onToggle(template.id, !template.enabled)}
                            >
                              {template.enabled ? "暂停" : "启用"}
                            </Button>
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              className="text-rose-600 dark:text-rose-400"
                              onClick={() => onRemove(template.id)}
                            >
                              删除
                            </Button>
                          </span>
                        </td>
                      </tr>
                    );
                  })
                )}
              </tbody>
            </table>
          </div>
          <p className="mt-3 text-[11px] text-muted-foreground">
            判定只用已收盘的 K 线：5m / 15m 读增量同步进库的 5m / 15m K 线，1h / 4h 读 1h
            （4h 由四根连续 1h 合成），1d 读日线。没有该周期数据的标的会被跳过，并在标的
            详情里标出，不用其它周期插值。
          </p>
        </CardContent>
      </Card>
    </>
  );
}

/** 容器：读文档与状态、提交整份文档；编辑弹窗由它承载。 */
export function NotifyRulesCard() {
  const [document, setDocument] = useState<NotifyRulesDocument>(EMPTY_DOCUMENT);
  const [status, setStatus] = useState<NotifyRuleStatusResponse | null>(null);
  const [atrPeriod, setAtrPeriod] = useState("20");
  const [atrMultiple, setAtrMultiple] = useState("1.5");
  const [autoThreshold, setAutoThreshold] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ open: boolean; templateId: string | null; draft: RuleDraft }>({
    open: false,
    templateId: null,
    draft: defaultDraft(),
  });
  const [dialogError, setDialogError] = useState<string | null>(null);

  const apply = (value: NotifyRulesDocument) => {
    setDocument(value);
    setAtrPeriod(String(value.atr_period));
    setAtrMultiple(value.atr_multiple);
    setAutoThreshold(value.auto_threshold);
  };

  useEffect(() => {
    let active = true;
    Promise.all([fetchNotifyRules(), fetchNotifyRuleStatus()])
      .then(([loaded, loadedStatus]) => {
        if (!active) return;
        apply(loaded);
        setStatus(loadedStatus);
      })
      .catch((reason: unknown) => {
        if (active) setError(messageOf(reason, "通知规则读取失败"));
      });
    return () => {
      active = false;
    };
  }, []);

  const submit = async (next: NotifyRulesDocument, message: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const saved = await updateNotifyRules(next);
      apply(saved);
      setStatus(await fetchNotifyRuleStatus());
      setNotice(message);
      return true;
    } catch (reason) {
      setError(messageOf(reason, "通知规则保存失败"));
      return false;
    } finally {
      setBusy(false);
    }
  };

  const saveThresholds = async () => {
    const period = Number(atrPeriod);
    const multiple = Number(atrMultiple);
    // 只挡明显坏掉的输入；正数与范围的最终判定仍在后端。
    if (!Number.isFinite(period) || !Number.isFinite(multiple) || period <= 0 || multiple <= 0) {
      setError("ATR 周期与倍数都必须是正数");
      return;
    }
    await submit(
      {
        ...document,
        auto_threshold: autoThreshold,
        atr_period: period,
        atr_multiple: atrMultiple.trim(),
      },
      "阈值参数已保存",
    );
  };

  const openAdd = () => {
    setDialogError(null);
    setDialog({
      open: true,
      templateId: null,
      draft: defaultDraft(document.atr_multiple),
    });
  };

  const openEdit = (templateId: string) => {
    const template = document.templates.find((item) => item.id === templateId);
    if (template === undefined) return;
    setDialogError(null);
    setDialog({ open: true, templateId, draft: draftFromTemplate(template) });
  };

  const submitDialog = async (draft: RuleDraft) => {
    setDialogError(null);
    const next =
      dialog.templateId === null
        ? withNewRule(document, draft)
        : withEditedRule(document, dialog.templateId, draft);
    setBusy(true);
    try {
      const saved = await updateNotifyRules(next);
      apply(saved);
      setStatus(await fetchNotifyRuleStatus());
      setDialog((value) => ({ ...value, open: false }));
      setNotice(dialog.templateId === null ? "规则已添加" : "规则已更新");
    } catch (reason) {
      // 弹窗不关：把后端那句话（含是哪一项不合法）留在弹窗里。
      setDialogError(messageOf(reason, "规则保存失败"));
    } finally {
      setBusy(false);
    }
  };

  const atrHint = (() => {
    const rows = status?.instruments ?? [];
    if (rows.length === 0) return null;
    const parts = rows
      .slice(0, 5)
      .map((row) =>
        row.equivalent_pct
          ? `${row.inst_id.split("-")[0]} ${row.equivalent_pct}%`
          : `${row.inst_id.split("-")[0]} 无日线`,
      );
    return `按 ${document.atr_multiple} × ATR 的当前等价幅度：${parts.join(" · ")}；无日线的标的需改用手动阈值。`;
  })();

  return (
    <>
      <NotifyRulesView
        document={document}
        status={status}
        atrPeriod={atrPeriod}
        atrMultiple={atrMultiple}
        autoThreshold={autoThreshold}
        busy={busy}
        error={error}
        notice={notice}
        onAdd={openAdd}
        onEdit={openEdit}
        onToggle={(templateId, enabled) =>
          void submit(withTemplateEnabled(document, templateId, enabled), enabled ? "规则已启用" : "规则已暂停")
        }
        onRemove={(templateId) => void submit(withoutTemplate(document, templateId), "规则已删除")}
        onAtrPeriodChange={setAtrPeriod}
        onAtrMultipleChange={setAtrMultiple}
        onAutoThresholdChange={setAutoThreshold}
        onSaveThresholds={() => void saveThresholds()}
      />
      <RuleDialog
        open={dialog.open}
        title={dialog.templateId === null ? "添加规则" : "修改规则"}
        draft={dialog.draft}
        atrHint={atrHint}
        busy={busy}
        error={dialogError}
        onClose={() => setDialog((value) => ({ ...value, open: false }))}
        onSubmit={(draft) => void submitDialog(draft)}
      />
    </>
  );
}
