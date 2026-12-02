/**
 * 标的详情页「异动提醒」区块（屏幕 B）：这个标的的生效规则 + 覆盖。
 *
 * 表里的每一行都是**合并后**的值（模板 + 该标的的覆盖），来源与覆盖了哪几个键由后端
 * 给出；覆盖行高亮，操作是「改」与「还原继承」。改一个标的时只写与模板不同的那些
 * 键（`overridePatch`），模板以后再改别的字段，这个标的仍然跟着变。
 *
 * 「在此标的加规则」与设置页「添加规则」是同一个弹窗，只是默认「添加到」不同。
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
  type NotifyRuleInstrumentAtr,
  type NotifyRuleStatusResponse,
  type NotifyRuleStatusRow,
} from "../../lib/api";
import {
  EMPTY_DOCUMENT,
  GLOBAL_SCOPE,
  atrStateText,
  channelText,
  defaultDraft,
  directionLabel,
  draftFromRow,
  kindLabel,
  periodStateText,
  rulesForInstrument,
  sourceLabel,
  thresholdEquivalent,
  thresholdStateText,
  thresholdText,
  withEditedRule,
  withNewRule,
  withoutOverride,
  type NotifyRulesDocument,
  type RuleDraft,
} from "../../lib/notify-rules";
import { cn } from "../../lib/utils";

const BADGE_WARN =
  "rounded-full border border-amber-600/40 bg-amber-500/10 px-2 py-0.5 text-[11px] font-medium text-amber-700 dark:text-amber-400";
const BADGE_NEUTRAL =
  "rounded-full border border-border px-2 py-0.5 text-[11px] font-medium text-muted-foreground";

function messageOf(reason: unknown, fallback: string): string {
  return reason instanceof Error ? reason.message : fallback;
}

/** 规则行上的状态徽标：缺数据、算不出阈值、已暂停，各自说各自的，不互相顶掉。 */
function rowStateBadges(row: NotifyRuleStatusRow): Array<{ text: string; tone: string }> {
  const badges: Array<{ text: string; tone: string }> = [];
  if (!row.enabled) badges.push({ text: "已暂停", tone: BADGE_NEUTRAL });
  if (row.period_state === "no_data") badges.push({ text: "无该周期数据", tone: BADGE_WARN });
  if (row.period_state === "stale") badges.push({ text: "数据滞后", tone: BADGE_WARN });
  const thresholdState = thresholdStateText(row.threshold_state);
  if (thresholdState) badges.push({ text: thresholdState, tone: BADGE_WARN });
  return badges;
}

export type InstrumentNotifyRulesViewProps = {
  instId: string;
  atr: NotifyRuleInstrumentAtr | undefined;
  document: NotifyRulesDocument;
  status: NotifyRuleStatusResponse | null;
  busy: boolean;
  error: string | null;
  notice: string | null;
  onAdd: () => void;
  onEdit: (row: NotifyRuleStatusRow) => void;
  onRestore: (templateId: string) => void;
};

export function InstrumentNotifyRulesView({
  instId,
  atr,
  status,
  busy,
  error,
  notice,
  onAdd,
  onEdit,
  onRestore,
}: InstrumentNotifyRulesViewProps) {
  const rows = rulesForInstrument(status?.rules ?? [], instId);
  const atrPeriod = status?.atr_period ?? 20;
  const noDaily = atr === undefined || atr.state === "no_daily";
  return (
    <Card data-section="instrument-notify-rules">
      <CardHeader className="pb-3">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle>异动提醒</CardTitle>
            <CardDescription>
              继承自全局模板；改过的项标「覆盖」，只影响这个标的。
            </CardDescription>
          </div>
          <Button type="button" size="sm" onClick={onAdd}>
            在此标的加规则
          </Button>
        </div>
        <p className="text-xs text-muted-foreground">
          最新收盘 <span className="font-mono tabular-nums">{atr?.last_close ?? "—"}</span> ·
          ATR{atrPeriod} <span className="font-mono tabular-nums">{atr?.atr ?? "—"}</span>（
          <span className="font-mono tabular-nums">
            {atr?.atr_pct ? `${atr.atr_pct}%` : "—"}
          </span>
          ）· 日线 <span className="font-mono tabular-nums">{atr?.daily_bars ?? 0}</span> 根
          {noDaily ? (
            <span className={cn(BADGE_WARN, "ml-2")}>{atrStateText(atr?.state ?? "no_daily")}</span>
          ) : null}
        </p>
      </CardHeader>
      <CardContent>
        {notice ? (
          <p className="mb-3 text-xs text-emerald-600 dark:text-emerald-400">{notice}</p>
        ) : null}
        {error ? (
          <p role="alert" className="mb-3 text-xs text-destructive">
            {error}
          </p>
        ) : null}
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="border-b text-xs text-muted-foreground">
              <tr>
                <th className="py-2 text-left font-medium">规则</th>
                <th className="py-2 text-left font-medium">周期</th>
                <th className="py-2 text-left font-medium">阈值</th>
                <th className="py-2 text-left font-medium">来源</th>
                <th className="py-2 text-left font-medium">渠道</th>
                <th className="py-2 text-right font-medium">操作</th>
              </tr>
            </thead>
            <tbody>
              {rows.length === 0 ? (
                <tr>
                  <td className="py-3 text-sm text-muted-foreground" colSpan={6}>
                    这个标的还没有生效的规则；点「在此标的加规则」建一条。
                  </td>
                </tr>
              ) : (
                rows.map((row) => {
                  const overridden = row.source === "override";
                  const badges = rowStateBadges(row);
                  const equivalent = thresholdEquivalent(row);
                  return (
                    <tr
                      key={`${row.template_id}-${row.inst_id}`}
                      data-source={row.source}
                      data-period-state={row.period_state}
                      className={cn(
                        "border-b last:border-0",
                        overridden ? "bg-amber-500/5 hover:bg-accent/40" : "hover:bg-accent/40",
                      )}
                    >
                      <td className="py-3">
                        <span className="font-medium">{kindLabel(row.kind)}</span>
                        <span className="ml-1 text-[11px] text-muted-foreground">
                          {directionLabel(row.direction)}
                        </span>
                        {badges.map((badge) => (
                          <span key={badge.text} className={cn(badge.tone, "ml-2")}>
                            {badge.text}
                          </span>
                        ))}
                        <span className="block text-[11px] text-muted-foreground">
                          {periodStateText(row.period_state)}
                          {row.metric_pct ? ` · 最近一根 ${row.metric_pct}%` : ""}
                        </span>
                      </td>
                      <td className="py-3 font-mono tabular-nums">{row.period}</td>
                      <td className="py-3">
                        <span className="font-mono tabular-nums">
                          {thresholdText(row, atrPeriod)}
                        </span>
                        {equivalent ? (
                          <span className="ml-1 text-[11px] text-muted-foreground">{equivalent}</span>
                        ) : null}
                      </td>
                      <td className="py-3">
                        <span className={overridden ? BADGE_WARN : BADGE_NEUTRAL}>
                          {sourceLabel(row)}
                        </span>
                        {overridden ? (
                          <span className="ml-1 text-[11px] text-muted-foreground">
                            {row.overridden_keys.length} 项
                          </span>
                        ) : null}
                      </td>
                      <td className="py-3 text-xs">{channelText(row.channels)}</td>
                      <td className="py-3 text-right">
                        <span className="inline-flex items-center gap-1">
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            disabled={busy}
                            onClick={() => onEdit(row)}
                          >
                            改
                          </Button>
                          {overridden ? (
                            <Button
                              type="button"
                              variant="ghost"
                              size="sm"
                              disabled={busy}
                              onClick={() => onRestore(row.template_id)}
                            >
                              还原继承
                            </Button>
                          ) : null}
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
          「还原继承」把这一项改回全局模板的值；删掉全部覆盖后，这个标的就完全跟随全局。
          判定只用已收盘 K 线，界面上的「当前」是最近一根已收盘窗口的幅度。
        </p>
      </CardContent>
    </Card>
  );
}

/** 容器：读文档与状态、提交整份文档；弹窗与设置页共用。 */
export function InstrumentNotifyRulesCard({ instId }: { instId: string }) {
  const [document, setDocument] = useState<NotifyRulesDocument>(EMPTY_DOCUMENT);
  const [status, setStatus] = useState<NotifyRuleStatusResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [dialog, setDialog] = useState<{ open: boolean; templateId: string | null; draft: RuleDraft }>({
    open: false,
    templateId: null,
    draft: defaultDraft(),
  });
  const [dialogError, setDialogError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    Promise.all([fetchNotifyRules(), fetchNotifyRuleStatus()])
      .then(([loaded, loadedStatus]) => {
        if (!active) return;
        setDocument(loaded);
        setStatus(loadedStatus);
      })
      .catch((reason: unknown) => {
        if (active) setError(messageOf(reason, "异动提醒读取失败"));
      });
    return () => {
      active = false;
    };
  }, [instId]);

  const submit = async (next: NotifyRulesDocument, message: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      setDocument(await updateNotifyRules(next));
      setStatus(await fetchNotifyRuleStatus());
      setNotice(message);
    } catch (reason) {
      setError(messageOf(reason, "异动提醒保存失败"));
    } finally {
      setBusy(false);
    }
  };

  const atr = status?.instruments.find((row) => row.inst_id === instId);

  const openAdd = () => {
    setDialogError(null);
    setDialog({
      open: true,
      templateId: null,
      draft: { ...defaultDraft(document.atr_multiple), scope: instId },
    });
  };

  const openEdit = (row: NotifyRuleStatusRow) => {
    setDialogError(null);
    setDialog({
      open: true,
      templateId: row.template_id,
      draft: { ...draftFromRow(row, document.atr_multiple), scope: instId },
    });
  };

  const submitDialog = async (draft: RuleDraft) => {
    setDialogError(null);
    setBusy(true);
    // 这个入口的两种「添加到」都落在当前标的上下文里：全局与只对本标的的差别由
    // `withNewRule` / `withEditedRule` 处理，这里只需要把标的传下去。
    // 「添加到」选全局就改模板本身（影响全部自选），选当前标的就只在这个标的上写覆盖。
    const next =
      dialog.templateId === null
        ? withNewRule(document, draft, instId)
        : withEditedRule(
            document,
            dialog.templateId,
            draft,
            draft.scope === GLOBAL_SCOPE ? undefined : instId,
          );
    try {
      setDocument(await updateNotifyRules(next));
      setStatus(await fetchNotifyRuleStatus());
      setDialog((value) => ({ ...value, open: false }));
      setNotice(dialog.templateId === null ? "规则已添加" : "规则已更新");
    } catch (reason) {
      setDialogError(messageOf(reason, "规则保存失败"));
    } finally {
      setBusy(false);
    }
  };

  const restore = (templateId: string) => {
    // 「还原继承」只删覆盖：模板本身不动，因此这个标的回到全局值，别的标的一点不受影响。
    void submit(withoutOverride(document, instId, templateId), "已还原继承");
  };

  const atrHint =
    atr === undefined
      ? null
      : atr.equivalent_pct
        ? `按 ${document.atr_multiple} × ATR${document.atr_period}，${instId} 当前等价幅度 ${atr.equivalent_pct}%。`
        : `${instId} 没有已收盘日线，算不出自动阈值；请改用手动百分比。`;

  return (
    <>
      <InstrumentNotifyRulesView
        instId={instId}
        atr={atr}
        document={document}
        status={status}
        busy={busy}
        error={error}
        notice={notice}
        onAdd={openAdd}
        onEdit={openEdit}
        onRestore={restore}
      />
      <RuleDialog
        open={dialog.open}
        title={dialog.templateId === null ? "在此标的加规则" : "修改规则"}
        instId={instId}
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
