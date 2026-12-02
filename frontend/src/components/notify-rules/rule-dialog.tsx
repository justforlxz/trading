/**
 * 添加 / 修改异动规则的弹窗：全局「添加规则」与标的详情「在此标的加规则」是同一个。
 *
 * 弹窗只管收集字段并交回一份 `RuleDraft`；「添加到全局还是某个标的」「这条规则是新加
 * 还是改已有的」由调用方决定——两处入口的差别就只有默认的「添加到」。
 *
 * 数字都以字符串提交：正数与范围的校验只在后端做一处（`app.alerts.notify_rules`），
 * 前端提前拦一遍会让两边的口径慢慢分叉。
 */

import { useEffect, useState } from "react";

import { Button } from "../ui/button";
import { Dialog } from "../ui/dialog";
import { cn } from "../../lib/utils";
import {
  CHANNEL_OPTIONS,
  DIRECTION_OPTIONS,
  GLOBAL_SCOPE,
  KIND_OPTIONS,
  PERIOD_OPTIONS,
  THRESHOLD_MODE_OPTIONS,
  type RuleDraft,
} from "../../lib/notify-rules";

const INPUT_CLASS =
  "h-9 w-full rounded-md border border-input bg-transparent px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring";

const LABEL_CLASS = "text-xs text-muted-foreground";

export type RuleDialogProps = {
  open: boolean;
  /** 弹窗标题与底部按钮文案由调用方给：「添加规则」/「修改规则」。 */
  title: string;
  /** 当前标的：给了才出现「只对 <标的>」这个选项，设置页没有标的上下文。 */
  instId?: string;
  draft: RuleDraft;
  /** ATR 等价幅度提示：已经由后端算好，弹窗只显示，不自己换算。 */
  atrHint: string | null;
  busy: boolean;
  error: string | null;
  onClose: () => void;
  onSubmit: (draft: RuleDraft) => void;
};

export function RuleDialog({
  open,
  title,
  instId,
  draft: initial,
  atrHint,
  busy,
  error,
  onClose,
  onSubmit,
}: RuleDialogProps) {
  const [draft, setDraft] = useState<RuleDraft>(initial);

  // 每次打开都从调用方给的值重新开始：上一次的编辑不能漏到下一次。
  useEffect(() => {
    if (open) setDraft(initial);
  }, [open, initial]);

  const update = (patch: Partial<RuleDraft>) => setDraft((value) => ({ ...value, ...patch }));
  const toggleChannel = (channel: string, checked: boolean) =>
    update({
      channels: checked
        ? [...draft.channels, channel].filter((item, index, list) => list.indexOf(item) === index)
        : draft.channels.filter((item) => item !== channel),
    });

  return (
    <Dialog
      open={open}
      title={title}
      description="添到全局对所有自选生效；添到某个标的只影响它"
      onClose={onClose}
      footer={
        <>
          <span className="text-xs text-muted-foreground">
            {draft.channels.length === 0 ? "至少选一个通知渠道" : `已选 ${draft.channels.length} 个渠道`}
          </span>
          <div className="flex items-center gap-2">
            <Button
              type="button"
              variant="ghost"
              size="sm"
              className="text-muted-foreground"
              onClick={onClose}
              disabled={busy}
            >
              取消
            </Button>
            <Button
              type="button"
              size="sm"
              onClick={() => onSubmit(draft)}
              disabled={busy || draft.channels.length === 0}
            >
              {busy ? "保存中…" : "保存"}
            </Button>
          </div>
        </>
      }
    >
      <div className="flex flex-col gap-3 px-6">
        <label className="flex flex-col gap-1.5">
          <span className={LABEL_CLASS}>添加到</span>
          <select
            className={INPUT_CLASS}
            value={draft.scope}
            onChange={(event) => update({ scope: event.target.value })}
          >
            <option value={GLOBAL_SCOPE}>全局模板（全部自选）</option>
            {instId === undefined ? null : <option value={instId}>只对 {instId}</option>}
          </select>
        </label>

        <div className="flex flex-wrap gap-3">
          <label className="flex min-w-0 flex-1 flex-col gap-1.5">
            <span className={LABEL_CLASS}>监控类型</span>
            <select
              className={INPUT_CLASS}
              value={draft.kind}
              onChange={(event) => update({ kind: event.target.value })}
            >
              {KIND_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
          <label className="flex min-w-0 flex-1 flex-col gap-1.5">
            <span className={LABEL_CLASS}>周期</span>
            <select
              className={INPUT_CLASS}
              value={draft.period}
              onChange={(event) => update({ period: event.target.value })}
            >
              {PERIOD_OPTIONS.map((option) => (
                <option key={option} value={option}>
                  {option}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="flex flex-col gap-1.5">
          <span className={LABEL_CLASS}>阈值方式</span>
          <div className="flex flex-wrap gap-2">
            {THRESHOLD_MODE_OPTIONS.map((option) => (
              <label
                key={option.value}
                className={cn(
                  "inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-sm",
                  draft.thresholdMode === option.value ? "border-ring" : undefined,
                )}
              >
                <input
                  type="radio"
                  name="threshold-mode"
                  checked={draft.thresholdMode === option.value}
                  onChange={() => update({ thresholdMode: option.value })}
                />
                <span>{option.label}</span>
              </label>
            ))}
          </div>
        </div>

        <div className="flex flex-wrap gap-3">
          {draft.thresholdMode === "atr" ? (
            <label className="flex min-w-0 flex-1 flex-col gap-1.5">
              <span className={LABEL_CLASS}>ATR 倍数</span>
              <input
                className={cn(INPUT_CLASS, "font-mono tabular-nums")}
                inputMode="decimal"
                value={draft.atrMultiple}
                onChange={(event) => update({ atrMultiple: event.target.value })}
              />
            </label>
          ) : (
            <label className="flex min-w-0 flex-1 flex-col gap-1.5">
              <span className={LABEL_CLASS}>阈值（%）</span>
              <input
                className={cn(INPUT_CLASS, "font-mono tabular-nums")}
                inputMode="decimal"
                value={draft.absolute}
                onChange={(event) => update({ absolute: event.target.value })}
              />
            </label>
          )}
          <label className="flex min-w-0 flex-1 flex-col gap-1.5">
            <span className={LABEL_CLASS}>方向</span>
            <select
              className={INPUT_CLASS}
              value={draft.direction}
              onChange={(event) => update({ direction: event.target.value })}
            >
              {DIRECTION_OPTIONS.map((option) => (
                <option key={option.value} value={option.value}>
                  {option.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        {atrHint ? (
          <div className="rounded-md border bg-muted/40 p-3">
            <p className="text-[11px] text-muted-foreground">{atrHint}</p>
          </div>
        ) : null}

        <div className="flex flex-col gap-1.5">
          <span className={LABEL_CLASS}>通知渠道</span>
          <div className="flex flex-wrap gap-2">
            {CHANNEL_OPTIONS.map((option) => (
              <label
                key={option.value}
                className="inline-flex items-center gap-2 rounded-md border px-3 py-1.5 text-sm"
              >
                <input
                  type="checkbox"
                  checked={draft.channels.includes(option.value)}
                  onChange={(event) => toggleChannel(option.value, event.target.checked)}
                />
                <span>{option.label}</span>
              </label>
            ))}
          </div>
        </div>

        <label className="flex flex-col gap-1.5">
          <span className={LABEL_CLASS}>重复抑制（分钟）</span>
          <input
            className={cn(INPUT_CLASS, "font-mono tabular-nums")}
            inputMode="numeric"
            value={draft.cooldownMinutes}
            onChange={(event) => update({ cooldownMinutes: event.target.value })}
          />
        </label>

        {error ? (
          <p role="alert" className="text-xs text-destructive">
            {error}
          </p>
        ) : null}
      </div>
    </Dialog>
  );
}
