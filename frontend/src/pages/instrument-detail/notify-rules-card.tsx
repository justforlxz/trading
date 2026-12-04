/**
 * 标的详情页「异动提醒」区块：这个标的的生效规则 + 覆盖。
 *
 * 详情页把它放在右栏（原型 detail-v8 第 4 块，约 71px），所以这里是**紧凑视图**：
 * 一条规则一行，只留规则名、来源、阈值与「改 / 还原继承」；周期、渠道、冷却这些
 * 编辑时才需要的字段放在弹窗里，不占版面。
 *
 * 表里的每一行都是**合并后**的值（模板 + 该标的的覆盖），来源与覆盖了哪几个键由后端
 * 给出；覆盖行高亮，操作是「改」与「还原继承」。改一个标的时只写与模板不同的那些
 * 键（`overridePatch`），模板以后再改别的字段，这个标的仍然跟着变。
 */

import { useEffect, useRef, useState } from "react";

import { Button } from "../../components/ui/button";
import { Card } from "../../components/ui/card";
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
  document,
  status,
  busy,
  error,
  notice,
  onAdd,
  onEdit,
  onRestore,
}: InstrumentNotifyRulesViewProps) {
  const rows = rulesForInstrument(status?.rules ?? [], instId);
  const atrPeriod = status?.atr_period ?? document.atr_period;
  const globalCount = document.templates.length;
  const noDaily = atr === undefined || atr.state === "no_daily";
  return (
    <Card data-section="instrument-notify-rules">
      <div className="flex items-baseline justify-between gap-2 px-3 pt-3 pb-2">
        <h2 className="text-sm font-semibold tracking-tight">异动提醒</h2>
        <button
          type="button"
          onClick={onAdd}
          className="text-[11px] text-muted-foreground hover:underline"
        >
          加规则
        </button>
      </div>
      {notice ? (
        <p className="px-3 pb-2 text-[11px] text-emerald-700 dark:text-emerald-400">{notice}</p>
      ) : null}
      {error ? (
        <p role="alert" className="px-3 pb-2 text-[11px] text-rose-700 dark:text-rose-400">
          {error}
        </p>
      ) : null}
      {rows.length === 0 ? (
        <p className="px-3 pb-3 text-[11px] text-muted-foreground">
          这个标的还没有生效的规则；全局默认 {globalCount} 条。
          {noDaily ? ` ${atrStateText(atr?.state ?? "no_daily")}，自动阈值不可用。` : null}
        </p>
      ) : (
        <ul className="flex flex-col px-3 pb-2">
          {rows.map((row) => {
            const overridden = row.source === "override";
            const badges = rowStateBadges(row);
            return (
              <li
                key={`${row.template_id}-${row.inst_id}`}
                data-source={row.source}
                data-period-state={row.period_state}
                title={channelText(row.channels)}
                className={cn(
                  "flex items-baseline justify-between gap-2 border-b py-1.5 last:border-0",
                  overridden && "bg-amber-500/5",
                )}
              >
                <span className="min-w-0 truncate text-xs">
                  <span className="font-medium">{kindLabel(row.kind)}</span>{" "}
                  {directionLabel(row.direction)}
                  <span className={cn(overridden ? BADGE_WARN : BADGE_NEUTRAL, "ml-1.5")}>
                    {sourceLabel(row)}
                  </span>
                  {badges.map((badge) => (
                    <span key={badge.text} className={cn(badge.tone, "ml-1.5")}>
                      {badge.text}
                    </span>
                  ))}
                  <span className="ml-1.5 text-[11px] text-muted-foreground">
                    {periodStateText(row.period_state)}
                  </span>
                </span>
                <span className="flex shrink-0 items-center gap-1">
                  <span className="font-mono tabular-nums text-[11px]">
                    {thresholdText(row, atrPeriod)}
                  </span>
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
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

/** 容器：读文档与状态、提交整份文档；弹窗与设置页共用。 */
export function InstrumentNotifyRulesCard({
  instId,
  addSignal = 0,
}: {
  instId: string;
  /** 每加一次就打开「加规则」弹窗；详情页头部的「设提醒」用它。 */
  addSignal?: number;
}) {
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

  // 「设提醒」只发一个递增信号；把 openAdd 存进 ref，effect 只依赖信号本身。
  const openAddRef = useRef(openAdd);
  useEffect(() => {
    openAddRef.current = openAdd;
  });
  useEffect(() => {
    if (addSignal === 0) return;
    openAddRef.current();
  }, [addSignal]);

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
