import { Link } from "react-router-dom";

import { Button } from "../../components/ui/button";
import { Dialog } from "../../components/ui/dialog";
import type {
  BacktestBatchResponse,
  BacktestDataSource,
  StrategyVersionDetail,
} from "../../lib/api";
import { BacktestLaunchForm } from "../strategies/backtest-launch-form";

export type BacktestLaunchDialogProps = {
  open: boolean;
  versions: StrategyVersionDetail[];
  versionsError: string | null;
  runSource: BacktestDataSource;
  onRunSourceChange: (source: BacktestDataSource) => void;
  onLaunched: (batch: BacktestBatchResponse) => void;
  onClose: () => void;
};

/**
 * 回测页的发起入口：弹窗里就是策略页、标的详情页共用的 `BacktestLaunchForm`，
 * 入参、默认值与校验规则因此只有一份，不用在这里再抄一遍。
 *
 * 表单比一屏高，所以只有表单区自己滚动，标题与底部「取消」始终留在视野里；
 * 高度用内联样式，对应的 Tailwind 高度类不在构建产物里（见 `.agents/spec/design/design.md` §3）。
 */
export function BacktestLaunchDialog({
  open,
  versions,
  versionsError,
  runSource,
  onRunSourceChange,
  onLaunched,
  onClose,
}: BacktestLaunchDialogProps) {
  return (
    <Dialog
      open={open}
      title="发起回测"
      description="选策略版本、标的与区间发起回测；提交后直接进 K 线回放。"
      maxWidth="48rem"
      onClose={onClose}
      footer={
        <div className="flex w-full items-center justify-end gap-2">
          <Button type="button" variant="ghost" className="text-muted-foreground" onClick={onClose}>
            取消
          </Button>
        </div>
      }
    >
      <div className="px-6 pb-6" style={{ maxHeight: "70vh", overflowY: "auto" }}>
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
            runSource={runSource}
            onRunSourceChange={onRunSourceChange}
            onLaunched={onLaunched}
          />
        )}
      </div>
    </Dialog>
  );
}
