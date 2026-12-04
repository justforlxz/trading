/**
 * 详情页「最近提醒」紧凑卡（原型 detail-v8 第 5 块，约 130px，三条）。
 *
 * 右栏只放最近三条，确认 / 忽略这些操作收进「全部 N 条」弹窗：弹窗里是原来的
 * `AlertList`，一条提醒的标题、级别、时间与处理方式都与旧版一致，只是不再常驻
 * 占用右栏高度。时间按 UTC 显示（MKACG-1033 的结论）。
 */

import { useEffect, useState } from "react";

import { AlertList } from "../../components/ui/alert-list";
import { Button } from "../../components/ui/button";
import { Card } from "../../components/ui/card";
import { Dialog } from "../../components/ui/dialog";
import {
  fetchAlerts,
  updateAlertStatus,
  type AlertItem,
  type AlertStatusUpdate,
} from "../../lib/api";
import { alertTypeLabel, severityLabel, severityTone, sortAlertsBySeverity } from "../../lib/alerts";
import { formatUtcTime } from "../../lib/display";
import { consumeHighlightAlert } from "../../lib/notifications";
import { cn } from "../../lib/utils";

function messageOf(reason: unknown): string {
  return reason instanceof Error ? reason.message : "提醒加载失败";
}

/** 右栏只显示这么多条；超出的进弹窗。 */
const RECENT_LIMIT = 3;

export function InstrumentAlertsCard({ instId }: { instId: string }) {
  const [items, setItems] = useState<AlertItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [resolvingId, setResolvingId] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);
  const [allOpen, setAllOpen] = useState(false);
  // 从浏览器通知点进来时要高亮的那条；键在挂载时消费一次就删。
  const [highlightId, setHighlightId] = useState<string | null>(null);

  useEffect(() => {
    setHighlightId(consumeHighlightAlert());
  }, []);

  useEffect(() => {
    let active = true;
    setLoading(true);
    setError(null);
    fetchAlerts({ status: "pending", instrumentId: instId }, 100)
      .then((response) => {
        if (!active) return;
        setItems(response.items);
      })
      .catch((reason: unknown) => {
        if (!active) return;
        setError(messageOf(reason));
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [instId, refreshToken]);

  const resolve = async (alertId: string, status: AlertStatusUpdate): Promise<void> => {
    setResolvingId(alertId);
    setError(null);
    try {
      await updateAlertStatus(alertId, status);
      setRefreshToken((token) => token + 1);
    } catch (reason: unknown) {
      setError(messageOf(reason));
    } finally {
      setResolvingId(null);
    }
  };

  const ordered = sortAlertsBySeverity(items);
  const recent = ordered.slice(0, RECENT_LIMIT);

  return (
    <>
      <Card data-section="instrument-alerts">
        <div className="flex items-baseline justify-between gap-2 px-3 pt-3 pb-2">
          <h2 className="text-sm font-semibold tracking-tight">最近提醒</h2>
          {items.length > 0 ? (
            <button
              type="button"
              onClick={() => setAllOpen(true)}
              className="text-[11px] text-muted-foreground hover:underline"
            >
              全部 {items.length} 条
            </button>
          ) : null}
        </div>
        {error ? (
          <p role="alert" className="px-3 pb-2 text-[11px] text-rose-700 dark:text-rose-400">
            {error}
          </p>
        ) : null}
        {loading && items.length === 0 ? (
          <p className="px-3 pb-3 text-[11px] text-muted-foreground">正在加载提醒…</p>
        ) : null}
        {!loading && items.length === 0 ? (
          <p className="px-3 pb-3 text-[11px] text-muted-foreground">当前标的没有待处理提醒。</p>
        ) : null}
        {recent.length > 0 ? (
          <ul className="flex flex-col px-3 pb-2">
            {recent.map((item) => (
              <li
                key={item.id}
                className="flex items-baseline justify-between gap-2 border-b py-1.5 last:border-0"
              >
                <span className="min-w-0 truncate text-xs">
                  <span
                    className={cn(
                      "mr-1.5 rounded-full border px-1.5 py-0.5 text-[10px] font-medium",
                      severityTone(item.severity),
                    )}
                    title={alertTypeLabel(item.type)}
                  >
                    {severityLabel(item.severity)}
                  </span>
                  {item.title}
                </span>
                <span className="shrink-0 font-mono tabular-nums text-[11px] text-muted-foreground">
                  {formatUtcTime(item.triggered_at, false)}
                </span>
              </li>
            ))}
          </ul>
        ) : null}
      </Card>

      <Dialog
        open={allOpen}
        title="最近提醒"
        description={`当前标的的待处理提醒，共 ${items.length} 条；确认或忽略后重新读取接口并写入活动流水。`}
        onClose={() => setAllOpen(false)}
        footer={
          <div className="flex items-center justify-end gap-2">
            <Button type="button" variant="outline" size="sm" onClick={() => setAllOpen(false)}>
              关闭
            </Button>
          </div>
        }
      >
        <AlertList
          items={ordered}
          onResolve={(alertId, status) => {
            void resolve(alertId, status);
          }}
          resolvingId={resolvingId}
          highlightId={highlightId}
          emptyText="当前标的没有待处理提醒。"
        />
      </Dialog>
    </>
  );
}
