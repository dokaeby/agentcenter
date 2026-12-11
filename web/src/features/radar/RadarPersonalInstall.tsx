import { PinnedInstallFlow, InstallExecution } from "./PinnedInstallFlow";
import { useRef, useState } from "react";
import { apiPost, ApiError } from "../../api/client";
import { useApi } from "../../api/hooks";
import { Modal, fmtTime } from "../../components/common";
import { t } from "../../i18n";
import { SkillRequestState } from "../skills/components/SkillRequestState";

export interface InstallCandidates {
  request_id?: string; status?: string; commit_sha?: string; truncated?: boolean;
  candidates?: { skill_path: string; folder_name: string }[]; failure_reason?: string;
}
export function validCandidateSelection(data: InstallCandidates | null, path: string) {
  return data?.status === "completed" && /^[a-f0-9]{40}$/i.test(data.commit_sha ?? "")
    && !!data.candidates?.some(candidate => candidate.skill_path === path);
}
export interface PersonalInstall {
  id: string; machine_id?: string; skill_source_id?: string; planned_folder_name?: string;
  package_sha256?: string; expires_at?: string; state?: string;
  asset_version_id?: string; scan_report_id?: string; risk?: string; license_state?: string; completeness?: string;
  install?: { state?: string; operation_id?: string | null; operation_status?: string | null };
}
export function PersonalInstallStatus({ item }: { item: PersonalInstall }) {
  const state = item.install?.state ?? "unknown";
  const known = ["verified_installed", "awaiting_inventory", "inventory_mismatch", "not_started"];
  return <article className="skills-card">
    <h4>{item.skill_source_id}/{item.planned_folder_name || "—"}</h4>
    <p>{item.machine_id}</p>
    <span className={state === "verified_installed" ? "pill online" : "pill waiting"}>
      {known.includes(state) ? t(`personalInstall.state.${state}`) : `${t("personalInstall.processing")}: ${state}`}
    </span>
    <p>{t("skillFlow.packageHash")}: <code>{item.package_sha256 || "—"}</code></p>
    <p>{t("skillFlow.expiry")}: {fmtTime(item.expires_at)}</p>
    {state === "inventory_mismatch" && <p role="status">{t("personalInstall.manual")}</p>}
    {item.install?.operation_id && <p>{t("personalInstall.operation")}: <code>{item.install.operation_id}</code></p>}
  </article>;
}
export function RecentPersonalInstalls() {
  const [tick, setTick] = useState(0);
  const query = useApi<{items?: PersonalInstall[]}>(`/api/v1/skills/personal-installs?_r=${tick}`, false);
  return <section>
    <h3>{t("personalInstall.recent")}</h3>
    <button type="button" onClick={() => setTick(n => n + 1)}>{t("common.refresh")}</button>
    <SkillRequestState loading={query.loading} error={query.error} status={query.status} />
    {!query.error && !query.loading && !query.data?.items?.length && <p>{t("personalInstall.empty")}</p>}
    {!query.error && <div className="skills-card-grid">{query.data?.items?.map(item => <InstallExecution key={item.id} consentId={item.id} initial={item} />)}</div>}
  </section>;
}
export function RadarPersonalInstall({ repo }: { repo: string }) {
  const [open, setOpen] = useState(false);
  const account = useApi<{current_org_id: string; organizations: {id: string; role: string}[]}>("/api/v1/me", false);
  const operator = !account.error && account.data?.organizations?.find(org => org.id === account.data?.current_org_id)?.role === "operator";
  return <>
    <button type="button" disabled={!operator} onClick={() => setOpen(true)}>{t("personalInstall.open")}</button>
    {open && <Modal title={t("personalInstall.open")} close={() => setOpen(false)} className="skill-publication-modal">
      <InstallPicker key={repo} repo={repo} />
    </Modal>}
  </>;
}
export function InstallPicker({ repo }: { repo: string }) {
  const [tick, setTick] = useState(0);
  const [selected, setSelected] = useState("");
  const [pinned, setPinned] = useState<{commit: string; path: string} | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const inFlight = useRef(false);
  const query = useApi<InstallCandidates>(`/api/v1/radar/install-candidates?${new URLSearchParams({repo, _r:String(tick)})}`, false);
  const data = query.error ? null : query.data;
  const ready = !query.loading && validCandidateSelection(data, selected);
  async function requestCandidates() {
    if (inFlight.current) return;
    inFlight.current = true; setBusy(true); setMessage(""); setSelected("");
    try {
      await apiPost("/api/v1/radar/install-candidates", {repo});
      setTick(n => n + 1);
    } catch (error) {
      setMessage(error instanceof ApiError ? `${t("personalInstall.error")}: ${error.code ?? `HTTP ${error.status}`}` : t("personalInstall.uncertain"));
    } finally { inFlight.current = false; setBusy(false); }
  }
  return <div className="panel-body personal-install-flow">
    <ol className="personal-install-steps" aria-label={t("personalInstall.steps")}>
      {["pick","import","scan","consent","execute","confirm"].map((step, i) => <li key={step} aria-current={i === 0 && !pinned ? "step" : undefined}>{t(`personalInstall.step.${step}`)}</li>)}
    </ol>
    <p><code>{repo}</code></p>
    <p className="panel-sub">{t("personalInstall.policy")}</p>
    <div className="work-controls">
      <button type="button" disabled={busy || !!pinned} onClick={() => void requestCandidates()}>{t("personalInstall.load")}</button>
      <button type="button" disabled={busy || !!pinned} onClick={() => {setSelected(""); setTick(n => n + 1);}}>{t("common.refresh")}</button>
    </div>
    <SkillRequestState loading={query.loading || busy} error={query.error} status={query.status} />
    {message && <p role="status">{message}</p>}
    {data && <p role="status">{t("personalInstall.candidateState")}: {data.status || "—"}{data.failure_reason && <> · {data.failure_reason}</>}</p>}
    {data?.commit_sha && <p>{t("skillFlow.commit")}: <code title={data.commit_sha}>{data.commit_sha.slice(0,12)}</code></p>}
    {data?.truncated && <p className="notice">{t("personalInstall.truncated")}</p>}
    {data?.status === "completed" && <fieldset disabled={busy || query.loading || !!pinned}>
      <legend>{t("personalInstall.choose")}</legend>
      {data.candidates?.map(candidate => <label className="personal-install-choice" key={candidate.skill_path}>
        <input type="radio" name="install-skill-path" checked={selected === candidate.skill_path} onChange={() => setSelected(candidate.skill_path)} />
        <span>{candidate.folder_name} <code>{candidate.skill_path}</code></span>
      </label>)}
      {!data.candidates?.length && <p>{t("personalInstall.noCandidates")}</p>}
    </fieldset>}
    {ready && <p role="status">{t("personalInstall.selected")}: <code>{selected}</code></p>}
    {ready && !pinned && <button type="button" disabled={busy} onClick={() => setPinned({commit: data!.commit_sha!, path:selected})}>{t("personalInstall.continue")}</button>}
    {pinned && <PinnedInstallFlow key={JSON.stringify(pinned)} repo={repo} commit={pinned.commit} path={pinned.path} />}
    <RecentPersonalInstalls />
  </div>;
}



