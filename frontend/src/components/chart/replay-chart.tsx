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
  /** 定位到某一笔：窗口按它以 ±60 根居中，并叠一个琥珀圆点标 `#N`；null 是全览。 */
  focus?: { index: number; label: string } | null;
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
  focus = null,
  onZoomChange,
  instId,
  className,
}: ReplayChartProps) {
  const focusIndex = focus === null ? null : focus.index;
  const kline = klineGeometry(bars, trades, cursor, zoom, focusIndex);
  const equity = equityGeometry(bars, cursor, zoom, focusIndex);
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
        data-markers={kline.markers.length + (kline.focusMarker === null ? 0 : 1)}
        data-focus-index={focusIndex === null ? undefined : focusIndex}
      >
        <defs>
          {/* 标记常驻（含窗口外的），绘制时裁到绘图区里，不糊到左侧价格刻度上。 */}
          <clipPath id="replay-plot-clip">
            <path
              d={`M${REPLAY_LABEL_WIDTH},0H${plotRight}V${KLINE_HEIGHT}H${REPLAY_LABEL_WIDTH}Z`}
            />
          </clipPath>
        </defs>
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

          <g clipPath="url(#replay-plot-clip)">
            {kline.markers.map((marker, position) => (
              <polygon
                key={`${marker.direction}-${marker.index}-${position}`}
                points={
                  marker.direction === "buy"
                    ? `${marker.x},${marker.y + 8} ${marker.x - 5},${marker.y} ${marker.x + 5},${marker.y}`
                    : `${marker.x},${marker.y - 8} ${marker.x - 5},${marker.y} ${marker.x + 5},${marker.y}`
                }
                className={
                  marker.direction === "buy"
                    ? "fill-sky-500 dark:fill-sky-400"
                    : "fill-purple-500 dark:fill-purple-400"
                }
                data-marker={marker.direction}
              >
                <title>{marker.direction === "buy" ? "买入" : "卖出"}</title>
              </polygon>
            ))}
          </g>

          {kline.focusMarker === null || focus === null ? null : (
            <g
              data-testid="replay-focus-marker"
              data-marker="focus"
              data-focus-index={kline.focusMarker.index}
            >
              <circle
                cx={kline.focusMarker.x}
                cy={kline.focusMarker.y}
                r={5}
                className="fill-amber-500 stroke-background"
                strokeWidth={1.5}
              />
              <text
                x={kline.focusMarker.x + 8}
                y={kline.focusMarker.y + 4}
                className="fill-amber-600 text-[10px] dark:fill-amber-400"
              >
                {focus.label}
              </text>
            </g>
          )}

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
