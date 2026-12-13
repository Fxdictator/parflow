function bettingUI() {
  return {
    sharedToken: '', sharedProp: null, sharedDraft: null, pressDraft: null,
    betData: null, betBusy: false, betSection: 'props', propDraft: null, entryDraft: null,
    amendDraft: null, teamDraft: null, pvpDraft: null, focusedProp: null, betClock: Date.now(), betOffset: 0,

    async shareProp(prop) {
      const flightLink = this.personalFlight?.share_url;
      const url = new URL(flightLink || location.origin);
      if (flightLink) url.searchParams.set('startapp', 'prop_' + prop.share_token);
      else {
        url.pathname = '/';
        url.searchParams.set('prop', prop.share_token);
      }
      if (flightLink && telegram?.openTelegramLink) {
        const summary = `ParFlow · ${prop.tier[0] + prop.tier.slice(1).toLowerCase()} ${this.compare(prop.comparison)} ${prop.target}`
          + ` · ${this.holeRange(prop.start, prop.end)} · ${this.oddsText(prop.odds)}×`;
        const share = new URL('https://t.me/share/url');
        share.search = new URLSearchParams({ url: url.href, text: summary });
        telegram.openTelegramLink(share.href);
      } else {
        try { await navigator.clipboard.writeText(url.href); this.notice = 'Prop link copied.'; }
        catch { this.error = 'This device could not copy the prop link.'; }
      }
    },
    async loadSharedProp({ quiet = false } = {}) {
      if (!this.sharedToken || (quiet && this.betBusy)) return;
      try {
        this.sharedProp = await api(`/shared-props/${this.sharedToken}`);
        this.betClock = Date.now();
        this.betOffset = Date.parse(this.sharedProp.server_time) - this.betClock;
      } catch (error) {
        if (!quiet) this.error = error.message;
      }
    },
    async leaveSharedProp() {
      this.sharedToken = ''; this.sharedProp = null; this.sharedDraft = null;
      this.error = ''; this.notice = '';
      window.history.replaceState(null, '', '/');
      try {
        if (!telegramData) await this.loadAccount();
        await this.loadDirectory();
      } catch (error) { this.error = error.message; }
    },
    openSharedEntry(counter) {
      this.sharedDraft = { counter, stake_amount: '', comparison: this.sharedProp.comparison,
        odds: this.oddsText(this.sharedProp.odds) };
    },
    async sharedChange(path, data, notice) {
      if (!this.online || this.betBusy) return false;
      this.betBusy = true; this.error = ''; this.notice = '';
      try {
        await api(`/shared-props/${this.sharedToken}${path}`, 'POST', data);
        await this.loadSharedProp();
        this.notice = notice;
        return true;
      } catch (error) {
        await this.loadSharedProp();
        this.error = error.message;
        return false;
      } finally { this.betBusy = false; }
    },
    async postSharedEntry() {
      const { stake_amount, counter, comparison, odds } = this.sharedDraft;
      const data = counter ? { stake_amount, counter, comparison, odds } : { stake_amount };
      if (await this.sharedChange('/entries', data, counter ? 'Counter-offer sent.' : 'Entry accepted.')) {
        this.sharedDraft = null;
      }
    },
    async decideSharedAmendment(accept) {
      await this.sharedChange('/amendment/decision', { accept },
        accept ? 'Amendment accepted.' : 'Your existing terms are kept.');
    },
    openPress(kind, wager) {
      const offer = wager.press_offer;
      if (!offer) return;
      this.pressDraft = { kind, id: wager.id, start: offer.start, end: offer.end,
        scope: 'SINGLE_HOLE', stake: offer.stake, remaining: offer.remaining_available };
    },
    async requestPress() {
      const { kind, id, start, scope, stake } = this.pressDraft;
      if (await this.betChange(`/bets/${kind}/${id}/presses`, 'POST', { start_hole: start, scope, stake },
        'Press requested. It takes effect after the leading side approves.')) this.pressDraft = null;
    },
    async decidePress(kind, wager, press, accept) {
      await this.betChange(`/bets/${kind}/${wager.id}/presses/${press.id}/decision`, 'POST',
        { accept }, accept ? 'Press approved.' : 'Press declined.');
    },
    pressStatus(press) {
      return press.status === 'PENDING' && Date.parse(press.closes_at) <= this.betClock + this.betOffset ?
        'EXPIRED' : press.status;
    },
    holeRange(start, end) { return start === end ? `Hole ${start}` : `Holes ${start}–${end}`; },

    async openBetTab(tab) {
      this.tab = tab;
      await this.loadBets();
    },
    async loadBets({ quiet = false } = {}) {
      if (!this.match || (this.betBusy && quiet)) return;
      try {
        const data = await api(`/matches/${this.matchId}/bets`);
        this.betData = data;
        this.betOffset = Date.parse(data.server_time) - Date.now();
        this.betClock = Date.now();
      } catch (error) {
        if (!quiet) this.error = error.message;
      }
    },
    async betChange(path, method, data, success) {
      if (this.betBusy || !this.online) return false;
      this.betBusy = true;
      this.error = ''; this.notice = '';
      try {
        await api(`/matches/${this.matchId}${path}`, method, data);
        await this.loadBets();
        if (success) this.notice = success;
        return true;
      } catch (error) {
        this.error = error.message;
        if (error.status === 409) await this.loadBets();
        return false;
      } finally {
        this.betBusy = false;
      }
    },
    get betsEditable() { return ['SETUP', 'LIVE'].includes(this.match?.status); },
    get sellingFlight() { return this.match.flights.find(flight => flight.player_ids.includes(this.player.id)); },
    get mayManageFlight() { return this.flight && (this.player.organizer || this.flight.scorekeeper_id === this.player.id); },
    get walletRows() {
      const wallet = this.betData?.wallet;
      return [['Prop net', wallet?.prop_net], ['Team net', wallet?.team_net], ['PvP net', wallet?.pvp_net]];
    },
    get visibleProps() {
      const props = this.betData?.props || [];
      return [...props].sort((a, b) => Number(b.id === this.focusedProp) - Number(a.id === this.focusedProp)
        || Number(this.windowOpen(b)) - Number(this.windowOpen(a)) || b.id - a.id);
    },
    get selectedTeamFlight() {
      return this.match.flights.find(flight => flight.id === Number(this.teamDraft?.flight));
    },

    mmk(value, showSign = false) {
      const amount = BigInt(value ?? '0');
      return (showSign && amount > 0n ? '+' : '') + amount.toLocaleString('en-US');
    },
    compare(comparison) { return comparison === 'STRICTLY_GREATER' ? '>' : '≥'; },
    oddsText(value) { return String(value).replace(/(\.\d*?[1-9])0+$|\.0+$/, '$1'); },
    windowOpen(window) {
      return window?.open && Date.parse(window.closes_at) > this.betClock + this.betOffset;
    },
    windowText(window) {
      const seconds = Math.max(0, Math.ceil((Date.parse(window.closes_at) - this.betClock - this.betOffset) / 1000));
      return this.windowOpen(window) ? `${Math.floor(seconds / 60)}m ${seconds % 60}s left` : 'Closed';
    },
    quote(stake, odds) {
      if (!/^[0-9]{1,19}$/.test(stake || '') || !/^\d+(?:\.\d{1,6})?$/.test(odds || '')) return null;
      const [whole, fraction = ''] = String(odds).split('.');
      const scale = 10n ** BigInt(fraction.length);
      return ((BigInt(stake) * BigInt(whole + fraction) + scale / 2n) / scale).toString();
    },
    openProp(parent = null) {
      const current = this.betData?.started_holes[this.sellingFlight?.id] || 0;
      this.propDraft = { tier: parent?.tier ?? 'PAR', target_count: parent ? 1 : 7, default_comparison: 'AT_LEAST',
        default_odds_multiplier: '1', birdie_counts_as_two: false, max_total_stake: '',
        start_hole: parent ? Math.min(18, Math.max(2, current + 1)) : 1, end_hole: 18,
        parent_prop_bet_id: parent?.id ?? null, window_minutes: 15 };
      this.betSection = 'props';
    },
    async postProp() {
      const { max_total_stake, ...draft } = this.propDraft;
      draft.max_total_stake = max_total_stake || null;
      if (draft.tier !== 'PAR') draft.birdie_counts_as_two = false;
      if (await this.betChange('/bets/props', 'POST', draft, 'Prop window opened.')) this.propDraft = null;
    },
    openEntry(prop, counter) {
      this.entryDraft = { prop_id: prop.id, counter, stake_amount: '', comparison: prop.comparison, odds: this.oddsText(prop.odds) };
    },
    async postEntry() {
      const { prop_id, stake_amount, counter, comparison, odds } = this.entryDraft;
      const terms = counter ? { stake_amount, counter, comparison, odds } : { stake_amount, counter };
      const message = counter ? 'Counter-offer sent to the seller.' : 'Entry accepted.';
      if (await this.betChange(`/bets/props/${prop_id}/entries`, 'POST', terms, message)) this.entryDraft = null;
    },
    openAmendment(prop) {
      this.amendDraft = { prop_id: prop.id, effective_from_hole: Math.min(18,
        Math.max(2, (this.betData.started_holes[prop.flight_id] || 0) + 1)),
        birdie_counts_as_two: prop.birdie_twice, adjusted_odds_multiplier: this.oddsText(prop.odds) };
    },
    async postAmendment() {
      const { prop_id, ...data } = this.amendDraft;
      if (await this.betChange(`/bets/props/${prop_id}/amendment`, 'POST', data, 'Amendment sent to accepted buyers.')) this.amendDraft = null;
    },
    async decideEntry(prop, entry, accept) {
      await this.betChange(`/bets/props/${prop.id}/entries/${entry.id}/decision`, 'POST', { accept },
        accept ? 'Counter-offer accepted.' : 'Counter-offer declined.');
    },
    async decideAmendment(prop, accept) {
      await this.betChange(`/bets/props/${prop.id}/amendment/decision`, 'POST', { accept },
        accept ? 'Amendment accepted.' : 'Your existing terms are kept.');
    },
    async startSelectedHole() {
      if (await this.betChange(`/flights/${this.flightId}/start-hole`, 'POST', { hole_number: this.hole },
        `Hole ${this.hole} started. Markets at this boundary are closed.`)) this.confirmation = null;
    },
    get liveHoleWindows() {
      return (this.betData?.props || []).filter(prop => prop.flight_id === this.flightId).flatMap(prop => {
        const windows = [];
        if (prop.start === this.hole && this.windowOpen(prop)) windows.push({ ...prop, windowKey: 'buys-' + prop.id });
        if (prop.amendment?.hole === this.hole && this.windowOpen(prop.amendment)) {
          windows.push({ ...prop.amendment, windowKey: 'amend-' + prop.id });
        }
        return windows;
      });
    },
    openTeam(row = null) {
      const flight = row ? this.match.flights.find(flight => flight.id === row.flight_id) :
        this.match.flights.find(flight => this.player.organizer || flight.scorekeeper_id === this.player.id);
      if (!flight) return;
      const personalSides = Object.fromEntries((this.personalFlight?.players || []).map(member =>
        [member.player_id, member.team === 'NONE' ? '' : member.team.toLowerCase()]));
      this.teamDraft = { flight: flight.id, start_hole: row?.start ?? 1, end_hole: row?.end ?? 18,
        base_stake_per_player: row?.stake ?? '', sides: row ? Object.fromEntries([
          ...row.a.map(id => [id, 'a']), ...row.b.map(id => [id, 'b']),
        ]) : personalSides, existing: Boolean(row) };
    },
    async saveTeam() {
      const { flight, start_hole, end_hole, base_stake_per_player, sides } = this.teamDraft;
      const ids = this.selectedTeamFlight?.player_ids || [];
      const data = { start_hole, end_hole, base_stake_per_player,
        team_a_player_ids: ids.filter(id => sides[id] === 'a'), team_b_player_ids: ids.filter(id => sides[id] === 'b') };
      if (await this.betChange(`/bets/flights/${flight}/team`, 'PUT', data, 'Team segment saved.')) this.teamDraft = null;
    },
    openPvP() { this.pvpDraft = { opponent_id: '', stake_per_hole: '', give_mode: 'NONE', give_receiver_id: null }; },
    suggestGive() {
      const draft = this.pvpDraft;
      const peer = this.betData.pvp_peers.find(player => player.id === Number(draft.opponent_id));
      const order = ['GOOD', 'MEDIUM', 'BEGINNER'];
      const a = order.indexOf(this.player.tier), b = order.indexOf(peer?.tier);
      const gap = a < 0 || b < 0 ? 0 : Math.abs(a - b);
      draft.give_mode = gap === 2 ? 'GIVE_4' : gap === 1 ? 'GIVE_2' : 'NONE';
      draft.give_receiver_id = gap ? (a > b ? this.player.id : peer.id) : null;
    },
    async postPvP() {
      const data = { ...this.pvpDraft };
      if (data.give_mode === 'NONE') data.give_receiver_id = null;
      if (await this.betChange('/bets/pvp', 'POST', data, 'Private offer sent.')) this.pvpDraft = null;
    },
    async decidePvP(pair, accept) {
      await this.betChange(`/bets/pvp/${pair.id}/decision`, 'POST', { accept },
        accept ? 'PvP offer accepted.' : 'PvP offer declined.');
    },
    settlementName(id) { return this.betData?.settlement?.players.find(row => row.player_id === id)?.name || this.name(id); },
    pvpName(id) { return this.betData?.pvp_peers.find(row => row.id === id)?.name || this.name(id); },
  };
}

if (typeof module !== 'undefined') module.exports = bettingUI;
