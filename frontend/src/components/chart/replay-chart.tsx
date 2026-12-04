import { useEffect, useRef } from "react";

import {
  EQUITY_HEIGHT,
  KLINE_HEIGHT,
  REPLAY_HEIGHT_TOTAL,
  REPLAY_LABEL_WIDTH,
  REPLAY_PAD_RIGHT,
  REPLAY_WIDTH,
  equityGeometry,
  klineGeometry,
  zoomWheel,
  type ReplayBar,
} from "../../lib/backtest-replay";
import { cn } from "../../lib/utils";

const UP_CLASS = "stroke-emerald-600 fill-emerald-600 dark:stroke-emerald-400 dark:fill-emerald-400";
const DOWN_CLASS = "stroke-rose-600 fill-rose-600 dark:stroke-rose-400 dark:fill-rose-400";
const LINE_CLASS = "stroke-sky-500";
const FUTURE_OPACITY = 0.2;

export type ReplayChartProps = {
  bars: ReplayBar[];
  trades: readonly { index: number; side: "buy" | "sell" }[];
  cursor: number;
  zoom: number;
  onZoomChange: (zoom: number) => void;
  instId: string;
  className?: string;
};

/**
 * 回放图：上面 K 线、下面该标的累计收益，两图共用一条时间轴。
 *
 * 光标之后的行情与成交画成暗色（`data-future="1"`，不透明度 0.2）：那些还没发生。
 * 滚轮缩放要 `preventDefault()`，React 的 `onWheel` 在根部是 passive 的，拦不住页面
 * 滚动，因此这里挂原生监听。
 */
export function ReplayChart({
  bars,
  trades,
  cursor,
  zoom,
  onZoomChange,
  instId,
  className,
}: ReplayChartProps) {
  const kline = klineGeometry(bars, trades, cursor, zoom);
  const equity = equityGeometry(bars, cursor, zoom);
  const containerRef = useRef<HTMLDivElement | null>(null);
  const onZoomChangeRef = useRef(onZoomChange);
  onZoomChangeRef.current = onZoomChange;
  // 滚轮监听只挂一次：倍率从 ref 读当前值，避免每次缩放都拆挂监听。
  const zoomRef = useRef(zoom);
  zoomRef.current = zoom;

  useEffect(() => {
    const node = containerRef.current;
    if (node === null) return;
    const handle = (event: WheelEvent) => {
      if (event.deltaY === 0) return;
      event.preventDefault();
      onZoomChangeRef.current(zoomWheel(zoomRef.current, event.deltaY));
    };
    node.addEventListener("wheel", handle, { passive: false });
    return () => node.removeEventListener("wheel", handle);
  }, []);

  const plotRight = REPLAY_WIDTH - REPLAY_PAD_RIGHT;
  const mode = kline.lineMode ? "折线" : "蜡烛";

  return (
    <div ref={containerRef} className={cn(className)} style={{ userSelect: "none" }}>
      <svg
        className="h-full w-full"
        viewBox={`0 0 ${REPLAY_WIDTH} ${REPLAY_HEIGHT_TOTAL}`}
        role="img"
        aria-label={`${instId} 回放，${mode}模式，显示 ${kline.range.visible} 根`}
        data-testid="replay-chart"
        data-mode={mode}
        data-visible={kline.range.visible}
      >
        <g data-chart="kline">
          {kline.priceTicks.map((tick) => (
            <g key={`tick-${tick.y}`}>
              <line
                x1={REPLAY_LABEL_WIDTH}
                x2={plotRight}
                y1={tick.y}
                y2={tick.y}
                strokeDasharray="2 6"
                className="stroke-border"
              />
              <text
                x={4}
                y={tick.y + 3}
                className="fill-muted-foreground text-[10px]"
              >
                {tick.label}
              </text>
            </g>
          ))}

          <text x={REPLAY_LABEL_WIDTH + 4} y={12} className="fill-muted-foreground text-[11px]">
            {instId}
            {kline.lineMode ? " · 折线（密度自动）" : ""}
          </text>

          {kline.candles.map((candle) => (
            <g
              key={candle.index}
              data-future={candle.future ? "1" : "0"}
              opacity={candle.future ? FUTURE_OPACITY : 1}
            >
              <line
                x1={candle.x}
                x2={candle.x}
                y1={candle.highY}
                y2={candle.lowY}
                strokeWidth={1}
                className={candle.up ? UP_CLASS : DOWN_CLASS}
              />
              <rect
                x={candle.bodyX}
                y={candle.bodyTop}
                width={candle.bodyWidth}
                height={candle.bodyHeight}
                className={candle.up ? UP_CLASS : DOWN_CLASS}
              />
            </g>
          ))}

          {kline.pastLine === "" ? null : (
            <polyline points={kline.pastLine} fill="none" strokeWidth={1.6} className={LINE_CLASS} />
          )}
          {kline.futureLine === "" ? null : (
            <polyline
              points={kline.futureLine}
              fill="none"
              strokeWidth={1.6}
              opacity={FUTURE_OPACITY}
              className={LINE_CLASS}
              data-future="1"
            />
          )}

          {kline.markers.map((marker) => (
            <polygon
              key={`${marker.direction}-${marker.index}`}
              points={
                marker.direction === "buy"
                  ? `${marker.x},${marker.y + 8} ${marker.x - 5},${marker.y} ${marker.x + 5},${marker.y}`
                  : `${marker.x},${marker.y - 8} ${marker.x - 5},${marker.y} ${marker.x + 5},${marker.y}`
              }
              className={
                marker.direction === "buy"
                  ? "fill-emerald-600 dark:fill-emerald-400"
                  : "fill-rose-600 dark:fill-rose-400"
              }
              data-marker={marker.direction}
            >
              <title>{marker.direction === "buy" ? "买入" : "卖出"}</title>
            </polygon>
          ))}

          <line
            x1={kline.cursorX}
            x2={kline.cursorX}
            y1={0}
            y2={KLINE_HEIGHT}
            strokeDasharray="3 3"
            className="stroke-foreground"
            opacity={0.35}
            data-testid="replay-cursor"
          />
        </g>

        <g data-chart="equity" transform={`translate(0 ${KLINE_HEIGHT})`}>
          <text x={4} y={12} className="fill-muted-foreground text-[11px]">
            该标的累计收益（USDT）
          </text>
          <text x={4} y={26} className="fill-muted-foreground text-[10px]">
            {equity.highLabel}
          </text>
          <text x={4} y={EQUITY_HEIGHT - 4} className="fill-muted-foreground text-[10px]">
            {equity.lowLabel}
          </text>
          {equity.futureLine === "" ? null : (
            <polyline
              points={equity.futureLine}
              fill="none"
              strokeWidth={1}
              opacity={FUTURE_OPACITY}
              className="stroke-muted-foreground"
              data-future="1"
            />
          )}
          {equity.pastLine === "" ? null : (
            <polyline
              points={equity.pastLine}
              fill="none"
              strokeWidth={1.8}
              className={LINE_CLASS}
            />
          )}
          {equity.cursorY === null ? null : (
            <circle cx={equity.cursorX} cy={equity.cursorY} r={3} className="fill-sky-500" />
          )}
        </g>
      </svg>
    </div>
  );
}
