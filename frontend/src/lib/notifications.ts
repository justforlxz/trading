/**
 * 浏览器通知：权限状态、弹出通知、点击跳转与去重。
 *
 * 边界（页面上也这样写，不假装支持做不到的事）：
 * - Notification API 只能由页面调用，权限必须在用户手势里申请，服务端无法替用户授权；
 * - 通知只在页面存在时有效，包括后台标签页；页面关闭后服务端仍会推送，但没有人弹窗；
 * - 权限被拒绝或用户没授权时不弹窗、不报错，只在设置页显示当前状态。
 *
 * 去重按 `alert_id` 记在内存与 `sessionStorage`：断线重连会重新收到同一批快照式的
 * 告警，用户不应该被同一个告警弹第二次。
 *
 * 点击跳转前把该提醒的 id 写进 `sessionStorage[HIGHLIGHT_ALERT_KEY]`，目标页读一次
 * 就删：跳转是一次整页导航，页面之间的状态只有 `sessionStorage` 能带过去。
 */

import type { AlertCreatedData } from "./stream";

export type NotificationPermissionState = "granted" | "denied" | "default" | "unsupported";

export const NOTIFIED_ALERTS_KEY = "trading.notified-alerts";
/** 点击通知后要高亮的提醒 id；目标页读一次就删。 */
export const HIGHLIGHT_ALERT_KEY = "highlight-alert";
const NOTIFIED_LIMIT = 200;

/** 浏览器不支持 Notification 时返回 `unsupported`，不把它当成「未授权」。 */
export function permissionState(value: string | null | undefined): NotificationPermissionState {
  if (value === "granted" || value === "denied" || value === "default") return value;
  return "unsupported";
}

export function notificationPermissionLabel(state: NotificationPermissionState): string {
  switch (state) {
    case "granted":
      return "已允许，新提醒会弹出系统通知";
    case "denied":
      return "已被浏览器拒绝，需要在浏览器站点设置里手动改回允许";
    case "default":
      return "尚未授权，点击「开启浏览器通知」后由浏览器询问";
    default:
      return "当前浏览器不支持系统通知";
  }
}

/**
 * 点击通知后要去的页面：有标的进详情页，没有标的（大盘 / 利率类）回首页。
 *
 * 返回的是站内路径而不是完整地址：浏览器通知由页面自己弹出，跳转也就发生在同一个
 * 站点里，不需要（也不该）知道站点对外的地址。
 */
export function alertNavigationPath(alert: { instrument_id: string | null }): string {
  const instId = alert.instrument_id?.trim() ?? "";
  return instId === "" ? "/" : `/watchlist/${encodeURIComponent(instId)}`;
}

type HighlightStorage = Pick<Storage, "setItem">;

/** 跳转前记下要高亮的提醒 id；`sessionStorage` 不可用时静默跳过，不影响跳转。 */
export function rememberAlertForHighlight(
  alertId: string,
  storage: HighlightStorage | null = safeSessionStorage(),
): void {
  if (storage === null) return;
  try {
    storage.setItem(HIGHLIGHT_ALERT_KEY, alertId);
  } catch {
    // 存储被禁用或写满：只是少了高亮，跳转本身照常进行。
  }
}

type HighlightReadStorage = Pick<Storage, "getItem" | "removeItem">;

/**
 * 读取并删除要高亮的提醒 id：键只消费一次，刷新后不再高亮。
 *
 * 读与删在同一次调用里完成，页面不需要记住「这条已经高亮过了」。
 */
export function consumeHighlightAlert(
  storage: HighlightReadStorage | null = safeSessionStorage(),
): string | null {
  if (storage === null) return null;
  try {
    const alertId = storage.getItem(HIGHLIGHT_ALERT_KEY);
    storage.removeItem(HIGHLIGHT_ALERT_KEY);
    return alertId === null || alertId.trim() === "" ? null : alertId;
  } catch {
    return null;
  }
}

export function alertNotificationTitle(alert: AlertCreatedData): string {
  return alert.title.trim() === "" ? "新提醒" : alert.title;
}

/** 通知正文：用服务端渲染好的那段文字；老数据没有 `message` 时回落到详情。 */
export function alertNotificationBody(alert: AlertCreatedData): string {
  const message = alert.message?.trim() ?? "";
  return message === "" ? alert.detail : message;
}

type StorageLike = Pick<Storage, "getItem" | "setItem">;

/** 已弹过的告警标识：内存 + `sessionStorage`，刷新后仍不重复弹。 */
export class NotifiedAlerts {
  private readonly ids: Set<string>;
  private readonly storage: StorageLike | null;
  private readonly limit: number;

  constructor(storage: StorageLike | null = safeSessionStorage(), limit = NOTIFIED_LIMIT) {
    this.storage = storage;
    this.limit = limit;
    this.ids = this.load();
  }

  has(id: string): boolean {
    return this.ids.has(id);
  }

  add(id: string): void {
    this.ids.add(id);
    this.persist();
  }

  private load(): Set<string> {
    const raw = this.storage?.getItem(NOTIFIED_ALERTS_KEY);
    if (raw === null || raw === undefined || raw === "") return new Set();
    try {
      const parsed: unknown = JSON.parse(raw);
      if (!Array.isArray(parsed)) return new Set();
      return new Set(parsed.filter((item): item is string => typeof item === "string"));
    } catch {
      // 存的内容坏了就当作空集合，不影响本次通知。
      return new Set();
    }
  }

  private persist(): void {
    if (this.storage === null) return;
    const values = [...this.ids].slice(-this.limit);
    try {
      this.storage.setItem(NOTIFIED_ALERTS_KEY, JSON.stringify(values));
    } catch {
      // sessionStorage 写满或被禁用时只影响下次去重，不影响本次弹窗。
    }
  }
}

function safeSessionStorage(): Storage | null {
  try {
    return window.sessionStorage;
  } catch {
    return null;
  }
}

type NotificationLike = {
  onclick: ((this: Notification, ev: Event) => unknown) | null;
  close: () => void;
};

export type NotificationDeps = {
  /** 构造函数形态；缺省读 `window.Notification`，测试可注入假实现。 */
  notification: (new (title: string, options?: NotificationOptions) => NotificationLike) | null;
  permission: NotificationPermissionState;
  seen: NotifiedAlerts;
  onActivate: (alert: AlertCreatedData) => void;
};

/**
 * 弹一条系统通知。返回是否真的弹出来了：权限不足与重复告警都返回 `false`，
 * 并且不抛错——后台通知失败不应该影响页面。
 */
export function notifyAlert(alert: AlertCreatedData, deps: NotificationDeps): boolean {
  if (deps.permission !== "granted" || deps.notification === null) return false;
  if (deps.seen.has(alert.id)) return false;
  let notification: NotificationLike;
  try {
    notification = new deps.notification(alertNotificationTitle(alert), {
      body: alertNotificationBody(alert),
      tag: alert.id,
    });
  } catch {
    return false;
  }
  notification.onclick = () => {
    // 先记下要高亮的提醒，再跳转：跳转是整页导航，之后就没有机会写了。
    rememberAlertForHighlight(alert.id);
    deps.onActivate(alert);
    try {
      window.focus();
    } catch {
      // 有些浏览器在后台标签页里禁止聚焦，忽略即可。
    }
    notification.close();
  };
  deps.seen.add(alert.id);
  return true;
}

/** 当前权限；浏览器没有 Notification 时返回 `unsupported`。 */
export function currentPermissionState(): NotificationPermissionState {
  if (typeof window === "undefined" || !("Notification" in window)) return "unsupported";
  return permissionState(window.Notification.permission);
}
