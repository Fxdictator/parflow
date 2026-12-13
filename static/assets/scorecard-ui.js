function scorecardGroups(ids, codes = {}) {
  const groups = ['A', 'B', 'NONE'].map(code => ({
    code, players: ids.filter(id => (codes[id] || 'NONE') === code),
  }));
  return groups.filter(group => group.players.length);
}

function scorecardOutcome(groups, readScore, hole) {
  const best = (code) => {
    const players = groups.find(group => group.code === code)?.players || [];
    const scores = players.map(id => readScore(id, hole));
    return scores.length && scores.every(Number.isInteger) ? Math.min(...scores) : null;
  };
  const a = best('A'), b = best('B');
  return { hole, a, b, outcome: a === null || b === null ? 'PENDING' : a === b ? 'PUSH' : a < b ? 'A' : 'B' };
}

function scorecardUI() {
  return {
    audit: null, auditId: null, auditBusy: false, receiptBusy: false,

    get scoreGroups() { return scorecardGroups(this.flight?.player_ids || [], this.flight?.team_codes || {}); },
    get teamCard() { return this.scoreGroups.some(group => group.code === 'A') && this.scoreGroups.some(group => group.code === 'B'); },
    get momentum() {
      const groups = this.scoreGroups;
      const read = (id, hole) => this.strokes(id, hole);
      return this.match.holes.map(hole => scorecardOutcome(groups, read, hole.hole_number));
    },
    get currentOutcome() { return scorecardOutcome(this.scoreGroups, (id, hole) => this.strokes(id, hole), this.hole); },
    bestStroke(id, code, hole) {
      if (!this.teamCard || code === 'NONE') return false;
      const result = hole === this.hole ? this.currentOutcome :
        scorecardOutcome(this.scoreGroups, (player, number) => this.strokes(player, number), hole);
      const best = code === 'A' ? result.a : result.b;
      return best !== null && best === this.strokes(id, hole);
    },
    teamLabel(code) { return code === 'NONE' ? 'Unassigned' : 'Team ' + code; },
    outcomeLabel(code) { return { A: 'Team A won', B: 'Team B won', PUSH: 'Push', PENDING: 'Awaiting scores' }[code] || '—'; },
    get winnerBanner() {
      const result = this.currentOutcome;
      if (result.outcome === 'PENDING') return 'Awaiting both teams’ scores';
      if (result.outcome === 'PUSH') return `Hole pushed · Tied at ${result.a}`;
      const [winner, loser] = result.outcome === 'A' ? [result.a, result.b] : [result.b, result.a];
      return `Team ${result.outcome} won · ${winner} vs ${loser}`;
    },
    async openSettlementAudit(event) {
      if (!event.target.open || this.auditBusy || this.auditId === this.matchId) return;
      const id = this.matchId;
      this.auditBusy = true;
      try {
        const data = await api(`/matches/${id}/settlement/audit`);
        if (this.matchId === id) {
          this.audit = data;
          this.auditId = id;
        }
      } catch (error) {
        if (this.matchId === id) this.error = error.message;
      } finally { this.auditBusy = false; }
    },
    auditName(id) { return this.audit?.scores.roster.find(row => row.id === id)?.name || this.name(id); },
    async downloadReceipt(kind) {
      if (this.receiptBusy) return;
      this.receiptBusy = true;
      try {
        const blob = await api(`/matches/${this.matchId}/settlement/receipts/${kind}`, 'GET', undefined, 'blob');
        const href = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = href;
        link.download = `parflow-${kind}.png`;
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(href), 1000);
      } catch (error) { this.error = error.message; }
      finally { this.receiptBusy = false; }
    },
  };
}

if (typeof module !== 'undefined') module.exports = { scorecardGroups, scorecardOutcome };
