/* The status feed is generated from GitHub Actions, not the operational database. */
(function () {
  "use strict";
  const copy = {
    ko: {
      unknown: "예약 수집 상태 확인 불가",
      stale: "예약 수집 상태가 오래됨",
      latest: "최근 예약 실행",
      recent: "최근 예약 실행 결과 (최대 6회)",
      success: "성공", failed: "실패/중단", pending: "대기/실행 중",
      database_audit: "DB 연결·점검", storage_guard: "DB 용량 제한",
      snapshot_prune: "스냅샷 정리", collection: "수집", quality: "품질검사",
      dashboard_export: "지도 내보내기", history_export: "이력 내보내기",
      dashboard_commit: "지도 반영", history_commit: "이력 반영",
      details: "Actions 로그", checked: "상태 조회",
      warning: "현재 지도는 마지막 반영 데이터를 유지합니다. 전국 동시 갱신을 의미하지 않습니다.",
    },
    en: {
      unknown: "Scheduled monitor status unavailable", stale: "Scheduled monitor status is stale",
      latest: "Latest scheduled attempt", recent: "Recent scheduled attempts (up to 6)",
      success: "succeeded", failed: "failed/stopped", pending: "pending/running",
      database_audit: "DB connectivity/audit", storage_guard: "DB capacity limit",
      snapshot_prune: "snapshot pruning", collection: "collection", quality: "quality",
      dashboard_export: "map export", history_export: "history export",
      dashboard_commit: "map commit", history_commit: "history commit",
      details: "Actions logs", checked: "Status checked",
      warning: "The map retains its last published data; this does not indicate a nationwide refresh.",
    },
  };
  function summarize(feed, now = Date.now()) {
    if (!feed || feed.schema_version !== 1 || !feed.available || !Array.isArray(feed.runs)
        || !feed.runs.length) return { kind: "unknown" };
    const generated = Date.parse(feed.generated_at);
    const counts = { success: 0, failed: 0, pending: 0 };
    for (const run of feed.runs) {
      if (run.status !== "completed") counts.pending++;
      else if (run.conclusion === "success") counts.success++;
      else counts.failed++;
    }
    const latest = feed.runs[0];
    const latestAt = Date.parse(latest.updated_at || latest.started_at || latest.created_at);
    const stale = !Number.isFinite(generated) || now - generated > 36 * 3600000
      || !Number.isFinite(latestAt) || now - latestAt > 36 * 3600000;
    return {
      kind: stale ? "stale" : counts.failed ? "failed" : counts.pending ? "pending" : "success",
      counts, latest, generated,
    };
  }
  function render(container, feed, lang, now) {
    const labels = copy[lang] || copy.ko;
    const model = summarize(feed, now);
    const doc = container.ownerDocument;
    container.dataset.health = model.kind;
    container.replaceChildren();
    const line = (value, tag = "div") => {
      const el = doc.createElement(tag);
      el.textContent = value;
      container.append(el);
      return el;
    };
    if (model.kind === "unknown") {
      line(labels.unknown, "strong");
      line(labels.warning);
      return;
    }
    const format = (date) => Number.isFinite(Date.parse(date))
      ? new Intl.DateTimeFormat(lang === "en" ? "en-GB" : "ko-KR", {
          timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit",
          hour: "2-digit", minute: "2-digit", hourCycle: "h23",
        }).format(new Date(date)) + " KST" : "-";
    if (model.kind === "stale") line(labels.stale, "strong");
    const { latest, counts } = model;
    const latestLabel = latest.status !== "completed" ? labels.pending
      : latest.conclusion === "success" ? labels.success : labels.failed;
    line(labels.latest + ": " + latestLabel + " · " + format(latest.started_at || latest.created_at), "strong");
    const stages = (Array.isArray(latest.failed_stages) ? latest.failed_stages : [])
      .filter((stage) => Object.prototype.hasOwnProperty.call(labels, stage))
      .map((stage) => labels[stage]);
    if (stages.length) line(stages.join(" · "));
    line(labels.recent + ": " + [counts.success + " " + labels.success,
      counts.failed + " " + labels.failed, counts.pending + " " + labels.pending].join(" / "));
    line(labels.checked + ": " + format(feed.generated_at));
    // Only link to the fixed repository and a numeric run ID. No raw logs or external URLs.
    if (Number.isSafeInteger(latest.id) && latest.id > 0) {
      const link = line(labels.details, "a");
      link.href = "https://github.com/youngj-kim/safetyzone_automation/actions/runs/" + latest.id;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    if (model.kind !== "success") line(labels.warning);
  }
  if (typeof module !== "undefined" && module.exports) module.exports = { summarize, render };
  if (typeof document === "undefined") return;
  const panel = document.getElementById("monitor-health");
  if (!panel) return;
  let feed = null;
  const draw = () => render(panel, feed, document.documentElement.lang);
  draw();
  new MutationObserver(draw).observe(document.documentElement, {
    attributes: true, attributeFilter: ["lang"],
  });
  fetch("data/monitor_attempts.json", { cache: "no-store" })
    .then((response) => {
      if (!response.ok) throw new Error("status unavailable");
      return response.json();
    })
    .then((value) => { feed = value; draw(); })
    .catch(() => draw());
})();
