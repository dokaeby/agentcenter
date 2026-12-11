import { useEffect, useState, type FormEvent } from "react";
import { ApiError } from "../../api/client";
import { useApi } from "../../api/hooks";
import { FieldTable, dash, fmtTime } from "../../components/common";
import { labelMap, t } from "../../i18n";
import { approveDevice, deviceVerifyPath, loginHref, type DeviceVerifyInfo } from "./api";
import {
  approveErrorKey,
  DEVICE_STATUSES,
  deviceCodeFromHash,
  devicePillClass,
  formatUserCode,
  isCompleteUserCode,
} from "./model";

const STATUS_LABELS = labelMap(DEVICE_STATUSES, "deviceStatus");

interface Notice {
  text: string;
  /** 401 — 로그인 링크를 함께 표시한다. */
  login?: boolean;
}

function LoginNotice({ kind, code }: { kind: "auth" | "forbidden"; code: string }) {
  return (
    <p className="notice" role="status">
      {kind === "auth" ? (
        <>
          {t("device.loginPre")}
          <a href={loginHref(code)}>{t("common.login")}</a>
          {t("device.loginPost")}
        </>
      ) : (
        t("common.insufficientRole")
      )}
    </p>
  );
}

/** 기기 코드 승인 섹션 — 설치기기가 표시한 XXXX-XXXX 코드를 운영자가 확인·승인한다.
 * 인프라 페이지의 섹션으로 렌더링된다(독립 메뉴 없음).
 *
 * 코드는 `#infra?code=...`(또는 구형 `#device?code=...`) 해시 쿼리로 들어오거나
 * 입력 필드로 받는다. 조회는 세션(operator+)이 필요하고, 승인은 요청 org 스코프에
 * 귀속된다. 승인 후 기기는 /device/token으로 커넥터를 만들며 이 화면은 상태만 갱신한다.
 */
export default function DeviceApprovalSection() {
  const [input, setInput] = useState(() => deviceCodeFromHash(location.hash));
  const [target, setTarget] = useState(() => {
    const code = deviceCodeFromHash(location.hash);
    return isCompleteUserCode(code) ? code : "";
  });
  const [tick, setTick] = useState(0);
  const [approving, setApproving] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);

  // 다른 탭/링크로 들어온 코드도 같은 화면에서 다시 조회한다.
  useEffect(() => {
    const sync = () => {
      const code = deviceCodeFromHash(location.hash);
      setInput(code);
      setTarget(isCompleteUserCode(code) ? code : "");
      setNotice(null);
    };
    window.addEventListener("hashchange", sync);
    return () => window.removeEventListener("hashchange", sync);
  }, []);

  const info = useApi<DeviceVerifyInfo>(target ? deviceVerifyPath(target, tick) : null, false);
  const authStatus = info.status === 401 ? "auth" : info.status === 403 ? "forbidden" : null;

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const code = formatUserCode(input);
    if (!isCompleteUserCode(code)) return;
    setInput(code);
    setTarget(code);
    setNotice(null);
    setTick((value) => value + 1);
    // 새로고침·링크 공유에도 코드가 남도록 해시 쿼리를 맞춘다.
    history.replaceState(null, "", `#infra?code=${encodeURIComponent(code)}`);
  };

  const approve = async (code: string) => {
    if (approving) return;
    setApproving(true);
    setNotice(null);
    try {
      const result = await approveDevice(code);
      setNotice({
        text: result.machine_name
          ? t("device.approvedFor", { machine: result.machine_name })
          : t("device.approved"),
      });
      setTick((value) => value + 1);
    } catch (err) {
      const status = err instanceof ApiError ? err.status : 0;
      setNotice({
        text: t(approveErrorKey(status)),
        login: status === 401,
      });
      // 404/409/410은 서버 상태가 바뀐 것 — 최신 상태를 다시 읽는다.
      if (status === 404 || status === 409 || status === 410) setTick((value) => value + 1);
    } finally {
      setApproving(false);
    }
  };

  const d = info.data;

  return (
    <>
      <section className="panel" aria-label={t("device.sectionAria")}>
        <header className="panel-head">
          <h2>{t("device.section")} <small>{t("device.sectionSub")}</small></h2>
        </header>
        <div className="panel-body">
          <form className="skill-form" onSubmit={submit} aria-label={t("device.formAria")}>
            <label>
              {t("device.codeLabel")}
              <input
                value={input}
                onChange={(e) => setInput(e.target.value)}
                placeholder={t("device.codePh")}
                aria-label={t("device.codeAria")}
                autoComplete="off"
                autoCapitalize="characters"
                spellCheck={false}
                maxLength={9}
              />
            </label>
            <div className="work-controls" style={{ padding: 0, justifyContent: "flex-end" }}>
              <button type="submit" disabled={!isCompleteUserCode(input)}>
                {t("device.submit")}
              </button>
            </div>
          </form>

          {!target ? (
            <p className="empty">{t("device.enterCode")}</p>
          ) : authStatus ? (
            <LoginNotice kind={authStatus} code={target} />
          ) : info.loading && !d ? (
            <p className="empty" role="status">{t("device.verifying")}</p>
          ) : info.status === 404 ? (
            <p className="notice" role="status">{t("device.unknownCode")}</p>
          ) : info.status === 410 ? (
            <p className="notice" role="status">{t("device.errExpired")}</p>
          ) : info.status === 409 ? (
            <p className="notice" role="status">{t("device.errConflict")}</p>
          ) : info.error && !d ? (
            <p className="empty" role="status">{t("device.loadFail")}</p>
          ) : d ? (
            <>
              <FieldTable
                rows={[
                  [t("device.userCode"), d.user_code],
                  [t("device.machineName"), dash(d.machine_name)],
                  [t("device.machineOs"), dash(d.machine_os)],
                  [
                    t("device.status"),
                    <span className={`pill ${devicePillClass(d.status)}`}>
                      {STATUS_LABELS[d.status as (typeof DEVICE_STATUSES)[number]] ?? t("common.unknownStatus")}
                    </span>,
                  ],
                  [t("device.expiresAt"), fmtTime(d.expires_at)],
                  [t("device.requestedAt"), fmtTime(d.requested_at)],
                ]}
              />
              {d.status === "pending" ? (
                <div className="work-controls" style={{ padding: 0 }}>
                  <button type="button" className="btn-primary" disabled={approving} onClick={() => void approve(target)}>
                    {approving ? t("device.approving") : t("device.approve")}
                  </button>
                </div>
              ) : d.status === "expired" ? (
                <p className="notice" role="status">{t("device.expiredNote")}</p>
              ) : notice ? null : (
                // 승인 성공 직후에는 성공 안내가 있으므로 "대기 중인 요청이 아닙니다"를 띄우지 않는다.
                <p className="empty">{t("device.alreadyApproved")}</p>
              )}
            </>
          ) : null}

          {notice && (
            <p className="notice" role="status">
              {notice.text}
              {notice.login && (
                <> <a href={loginHref(target)}>{t("common.login")}</a></>
              )}
            </p>
          )}
        </div>
      </section>
    </>
  );
}
