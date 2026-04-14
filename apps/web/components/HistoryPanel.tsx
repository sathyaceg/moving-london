import { StationDetail } from "../lib/types";

type HistoryPanelProps = {
  station: StationDetail;
};

export function HistoryPanel({ station }: HistoryPanelProps) {
  return (
    <aside className="history-panel">
      <div className="history-panel__header">
        <p className="eyebrow">Station history</p>
        <h2>{station.name}</h2>
        <p className="history-panel__meta">
          {station.locality} · {station.borough} · Opened {station.opened}
        </p>
        <p className="history-panel__role">{station.line_role}</p>
      </div>
      <div className="history-panel__events">
        {station.history.map((event) => (
          <article className="history-card" key={event.id}>
            <div className="history-card__topline">
              <span>{event.date_label}</span>
              <span>{event.category}</span>
            </div>
            <h3>{event.title}</h3>
            <p className="history-card__summary">{event.summary}</p>
            <p>{event.body}</p>
          </article>
        ))}
      </div>
    </aside>
  );
}

