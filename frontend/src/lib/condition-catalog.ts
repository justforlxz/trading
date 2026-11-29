/**
 * 回测条件的指标清单：只在需要时向后端要一次，下拉选项与参数默认值都由它决定。
 *
 * 清单读不到时界面必须停下来，不用内置清单顶替——前端写死指标就失去了「与后端同源」。
 */

import { useEffect, useState } from "react";

import { fetchConditionCatalog, type ConditionCatalogResponse } from "./api";

export type ConditionCatalogState = {
  catalog: ConditionCatalogResponse | null;
  loading: boolean;
  error: string | null;
};

export function useConditionCatalog(): ConditionCatalogState {
  const [state, setState] = useState<ConditionCatalogState>({
    catalog: null,
    loading: true,
    error: null,
  });

  useEffect(() => {
    let active = true;
    fetchConditionCatalog()
      .then((catalog) => {
        if (active) setState({ catalog, loading: false, error: null });
      })
      .catch((reason: unknown) => {
        if (!active) return;
        setState({
          catalog: null,
          loading: false,
          error: reason instanceof Error ? reason.message : "指标清单加载失败",
        });
      });
    return () => {
      active = false;
    };
  }, []);

  return state;
}