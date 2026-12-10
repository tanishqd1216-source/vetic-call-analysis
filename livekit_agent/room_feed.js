// Live call data the agent sends through the call itself (see room_feed.py):
// the call's state for Call Progress, and each turn's latency.
//
// The calling pages ask the console for these first. Where the console has
// nothing to give, because it runs apart from the agent and shares no disk
// with it (a hosted console), they use what arrived here instead.
(function () {
  const STATE = 'meridian.call_state';
  const LATENCY = 'meridian.latency';
  const feed = { state: null, rows: [] };

  function read(participant) {
    const attributes = (participant && participant.attributes) || {};
    if (attributes[STATE]) {
      try { feed.state = JSON.parse(attributes[STATE]); } catch (e) { /* not ours */ }
    }
    if (attributes[LATENCY]) {
      try {
        const row = JSON.parse(attributes[LATENCY]);
        if (!feed.rows.some((r) => r.call_id === row.call_id && r.turn === row.turn)) feed.rows.push(row);
      } catch (e) { /* not ours */ }
    }
  }

  // Call once for each new call, right after the Room is created.
  feed.watch = function (room, LK) {
    feed.state = null;
    feed.rows = [];
    room.on(LK.RoomEvent.ParticipantAttributesChanged, (changed, participant) => read(participant));
    room.on(LK.RoomEvent.ParticipantConnected, read);
    room.on(LK.RoomEvent.Connected, () => room.remoteParticipants.forEach(read));
    room.on(LK.RoomEvent.Disconnected, () => {
      // The agent's last word on the call may not arrive before the room closes.
      if (feed.state && feed.state.active) feed.state = Object.assign({}, feed.state, { active: false, phase: 'Ended' });
    });
  };

  // The rows in the shape /api/latency_live answers with, or null if there are none.
  feed.latency = function (recent, rolling) {
    if (!feed.rows.length) return null;
    const rows = feed.rows.slice().sort((a, b) => a.turn - b.turn);
    const lastOf = (n) => (n > 0 ? rows.slice(-n) : rows);
    const totals = lastOf(rolling || 20).map((r) => r.total).sort((a, b) => a - b);
    const middle = Math.floor(totals.length / 2);
    const median = totals.length % 2 ? totals[middle] : (totals[middle - 1] + totals[middle]) / 2;
    const round = (v) => Math.round(v * 1000) / 1000;
    return {
      rows_total: rows.length,
      recent: lastOf(recent || 40),
      rolling: {
        count: totals.length,
        mean: round(totals.reduce((sum, v) => sum + v, 0) / totals.length),
        p50: round(median),
        p95: round(totals[Math.max(0, Math.floor(totals.length * 0.95) - 1)]),
      },
      latest: rows[rows.length - 1],
      seconds_since_last_turn: null,
    };
  };

  window.roomFeed = feed;
})();
