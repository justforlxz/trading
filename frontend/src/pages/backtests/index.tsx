import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";

import { PageHeading } from "../../components/layout/page-parts";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "../../components/ui/card";
import {
  deleteBacktest,
  fetchBacktest,
  fetchBacktestRanking,
  fetchBacktests,
  fetchStrategies,
  fetchStrategyVersions,
  type BacktestBatchResponse,
  type BacktestDataSource,
  type BacktestDetailResponse,
  type BacktestMetric,
  type BacktestRankingResponse,
  type BacktestRunSummary,
  type StrategyVersionDetail,
} from "../../lib/api";
import { replayHref } from "../../lib/backtest-replay";
import { BacktestLaunchForm } from "../strategies/backtest-launch-form";
import { BacktestDetailPanel } from "./backtest-detail";
import { BacktestHistoryPanel } from "./backtest-history";
import { BacktestRankingPanel } from "./backtest-ranking";

/**
 * 回测页：发起回测 → 排名 → 历史结果 → 单条结果。
 *
 * 入口是「策略与回测」页共用的 `BacktestLaunchForm`（版本、标的、区间、周期与回填成本预览），
 * 发起后直接进回放页。指标、逐腿贡献、净敞口都由后端算好返回，前端不做派生计算。
 */
export default function BacktestsPage() {
  const [dataSource, setDataSource] = useState<BacktestDataSource>("okx_spot");
  const [metric, setMetric] = useState<BacktestMetric>("total_return_pct");
  const [runs, setRuns] = useState<BacktestRunSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [ranking, setRanking] = useState<BacktestRankingResponse | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [detail, setDetail] = useState<BacktestDetailResponse | null>(null);
  const [versions, setVersions] = useState<StrategyVersionDetail[]>([]);
  const [versionsError, setVersionsError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [searchParams] = useSearchParams();
  const navigate = useNavigate();
  const queryRunId = searchParams.get("run");

  const reload = useCallback(
    (source: BacktestDataSource, rankingMetric: BacktestMetric) =>
      Promise.all([fetchBacktests(source), fetchBacktestRanking(source, rankingMetric)]).then(
        ([listing, ranked]) => {
          setRuns(listing.items);
          setTotal(listing.total);
          setRanking(ranked);
        },
      ),
    [],
  );

  useEffect(() => {
    let active = true;
    reload(dataSource, metric).catch((reason: unknown) => {
      if (active) setError(reason instanceof Error ? reason.message : "回测数据加载失败");
    });
    return () => {
      active = false;
    };
  }, [dataSource, metric, reload]);

  // 入口要按策略版本的周期过滤，因此先把每个策略的版本目录取全；策略数量是个位数，
  // 这是本页唯一的多请求来源，且只在进入页面时发生一次。
  useEffect(() => {
    let active = true;
    fetchStrategies()
      .then((listing) =>
        Promise.all(
          listing.items.map((strategy) =>
            fetchStrategyVersions(strategy.id).then((page) => page.items),
          ),
        ),
      )
      .then((pages) => {
        if (active) setVersions(pages.flat());
      })
      .catch((reason: unknown) => {
        if (active) {
          setVersionsError(reason instanceof Error ? reason.message : "策略版本加载失败");
        }
      });
    return () => {
      active = false;
    };
  }, []);

  const openDetail = useCallback((runId: string) => {
    setError(null);
    fetchBacktest(runId)
      .then((value) => {
        setDetail(value);
        setSelectedRunId(value.run.run_id);
      })
      .catch((reason: unknown) => {
        setError(reason instanceof Error ? reason.message : "回测结果加载失败");
      });
  }, []);

  useEffect(() => {
    if (queryRunId === null) return;
    openDetail(queryRunId);
  }, [queryRunId, openDetail]);

  const remove = (runId: string) => {
    if (!window.confirm(`删除回测记录 ${runId}？`)) return;
    setError(null);
    deleteBacktest(runId)
      .then(() => {
        if (selectedRunId === runId) {
          setSelectedRunId(null);
          setDetail(null);
        }
        return reload(dataSource, metric);
      })
      .catch((reason: unknown) => {
        setError(reason instanceof Error ? reason.message : "删除失败");
      });
  };

  const launched = (batch: BacktestBatchResponse) => {
    void reload(dataSource, metric).catch(() => undefined);
    // 一批回测按标的分成多条运行，回放页按这批运行标识打开，标题行右侧可以逐个切换。
    navigate(replayHref(batch.run_ids));
  };

  return (
    <>
      <PageHeading
        eyebrow="Backtests"
        title="回测"
        description="选策略版本、标的与区间发起回测，发起后直接进 K 线回放；下面的排行与历史结果按数据源分开查看，数值全部来自后端。"
      />

      {error ? (
        <p className="mb-6 rounded-md border border-destructive/40 px-3 py-2 text-sm text-destructive">
          {error}
        </p>
      ) : null}

      <div className="grid gap-6">
        <label className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">数据源</span>
          <select
            className="h-9 rounded-md border border-input bg-transparent px-3 text-sm outline-none focus-visible:ring-2 focus-visible:ring-ring"
            value={dataSource}
            onChange={(event) => setDataSource(event.target.value as BacktestDataSource)}
          >
            <option value="okx_spot">OKX 现货（okx_spot）</option>
            <option value="okx_swap">OKX 永续（okx_swap）</option>
            <option value="okx">未区分形态的旧数据（okx）</option>
          </select>
          <span className="text-xs text-muted-foreground">
            只影响读取哪些已保存的结果，不做跨源聚合。
          </span>
        </label>

        <Card>
          <CardHeader>
            <CardTitle>发起回测</CardTitle>
            <CardDescription>
              标的多选、时间范围五档或自定义天数；周期按范围推荐、可手动改，改后立刻显示要补多少根
              K 线。数据不足的标的在勾选处直接标注最早可用时间。
            </CardDescription>
          </CardHeader>
          <CardContent>
            {versionsError !== null ? (
              <p className="text-sm text-destructive">{versionsError}</p>
            ) : versions.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                还没有可发起回测的策略版本。先在{" "}
                <Link to="/strategies" className="underline underline-offset-4">
                  策略与回测
                </Link>{" "}
                里建一个。
              </p>
            ) : (
              <BacktestLaunchForm
                versions={versions}
                runSource={dataSource}
                onRunSourceChange={setDataSource}
                onLaunched={launched}
              />
            )}
          </CardContent>
        </Card>

        <BacktestRankingPanel
          ranking={ranking}
          metric={metric}
          selectedRunId={selectedRunId}
          onMetricChange={setMetric}
        />

        <BacktestHistoryPanel
          runs={runs}
          total={total}
          selectedRunId={selectedRunId}
          onSelect={openDetail}
          onDelete={remove}
        />

        {detail ? <BacktestDetailPanel detail={detail} /> : null}
      </div>
    </>
  );
}
