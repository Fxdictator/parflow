const telegram = window.Telegram?.WebApp;
const telegramData = telegram?.initData || '';
const telegramId = telegramData ? telegram.initDataUnsafe?.user?.id : null;
const params = new URLSearchParams(location.search);
const startPayload = telegram?.initDataUnsafe?.start_param || params.get('tgWebAppStartParam') || '';
const propLink = startPayload.match(/^prop_([0-9a-f]{48})$/)?.[1] || params.get('prop') || '';
const personalLink = Number(startPayload.match(/^flight_(\d+)$/)?.[1] || params.get('flight')) || null;
const deepLink = startPayload.match(/^match_(\d+)(?:_(guest)|_prop_(\d+))?$/);

async function api(path, method = 'GET', body, responseType = 'json') {
  const headers = { Accept: 'application/json' };
  if (telegramData) headers['X-Telegram-Init-Data'] = telegramData;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch('/api/v1' + path, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: 'no-store',
    signal: AbortSignal.timeout ? AbortSignal.timeout(12000) : undefined,
  });
  if (response.ok && responseType === 'blob') return response.blob();
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data?.detail;
    const message = typeof detail === 'string' ? detail : detail?.code === 'score_conflict'
      ? 'This score changed on another device.' : Array.isArray(detail)
        ? detail.map(error => error.msg.replace(/^Value error, /, '')).join(' · ') : 'ParFlow could not complete the request.';
    throw Object.assign(new Error(message), { status: response.status, detail });
  }
  return data;
}

function loadCache(key) {
  try { return JSON.parse(localStorage.getItem(key)); }
  catch { return null; }
}

const tierNames = { GOOD: 'Good', MEDIUM: 'Medium', BEGINNER: 'Beginner', UNRATED: '<5 Rds' };
const statusNames = { REGISTRATION: 'Registration open', SETUP: 'Flight setup', LIVE: 'Live round', SETTLED: 'Scores locked' };

document.addEventListener('alpine:init', () => {
  Alpine.data('parflow', () => {
    const state = {
    loading: true, busy: false, syncing: false, online: navigator.onLine, error: '', notice: '',
    match: null, queue: [], journal: null, scope: null, matchId: null,
    tab: 'lobby', hole: 1, flightId: null, scoreMode: 'hole',
    draft: null, confirmation: null, guestOpen: false, guestName: '', guestBind: null,
    courses: [], thresholds: null, editCourse: null, newMatch: false, matchForm: {}, account: null, matches: [],
    signInOptions: {}, email: '', bindUrl: '', demo: false,
    statuses: statusNames, tiers: tierNames,

    async init() {
      this.$watch('hole', () => { if (this.confirmation === 'start-hole') this.confirmation = null; });
      telegram?.ready();
      telegram?.expand();
      navigator.serviceWorker?.register('/sw.js').catch(() => {});
      window.addEventListener('online', () => { this.online = true; this.reconnect(); });
      window.addEventListener('offline', () => { this.online = false; });
      window.addEventListener('storage', event => {
        if (this.journal && event.key?.startsWith(this.journal.prefix)) this.updateQueue();
      });
      window.addEventListener('focus', () => this.reconnect());
      setInterval(() => { this.betClock = Date.now(); }, 1000);
      setInterval(() => {
        if (document.hidden) return;
        if (this.sharedToken) this.loadSharedProp({ quiet: true });
        if (this.match && ['bets', 'wallet', 'scorecard'].includes(this.tab)) this.loadBets({ quiet: true });
      }, 8000);
      document.addEventListener('visibilitychange', () => {
        if (!document.hidden) this.reconnect();
      });
      setInterval(() => {
        if (this.match && !document.hidden) this.reconnect();
      }, 25000);
      try {
        const magic = new URLSearchParams(location.hash.slice(1)).get('sign-in');
        if (magic) {
          history.replaceState(null, '', location.pathname + location.search);
          await api('/auth/magic/consume', 'POST', { token: magic });
        }
        if (/^[0-9a-f]{48}$/.test(propLink)) {
          this.sharedToken = propLink;
          await this.loadSharedProp();
          if (!this.sharedProp && !telegramData) await this.loadAccount().catch(() => {});
          return;
        }
        if (personalLink) {
          const remembered = telegramId && loadCache(`parflow:tg:${telegramId}:flight:${personalLink}`);
          if (remembered) {
            this.matchId = remembered;
            this.flightFocus = personalLink;
            const lastProfile = loadCache(this.profileKey);
            if (lastProfile) this.openCache(`tg:${telegramId}:player:${lastProfile}`);
          }
          await this.openPersonalFlight(personalLink);
          return;
        }
        this.matchId = Number(deepLink?.[1] || params.get('match')) || null;
        if (this.matchId && telegramId) {
          const lastProfile = loadCache(this.profileKey);
          if (lastProfile) this.openCache(`tg:${telegramId}:player:${lastProfile}`);
        }
        if (!this.matchId && !telegramData && params.has('legacy')) {
          const demo = await api('/demo').catch(() => null);
          this.matchId = demo?.id || null;
          this.demo = Boolean(this.matchId);
        }
        if (this.matchId) {
          await this.refresh(true);
          if (deepLink?.[3]) {
            this.focusedProp = Number(deepLink[3]);
            await this.openBetTab('bets');
          } else if (this.tab === 'scorecard') {
            await this.loadBets({ quiet: true });
          }
          if (deepLink?.[2] && this.match?.viewer.organizer && this.match.status === 'REGISTRATION') this.guestOpen = true;
          await this.flush();
        } else {
          if (!telegramData) await this.loadAccount();
          await this.loadDirectory();
        }
      } catch (error) {
        if (!error.status) this.online = false;
        if (error.status === 403 || error.status === 404) this.match = null;
        if (!this.match || error.status) this.error = error.message;
        if (!telegramData && !this.match) {
          await this.loadAccount().catch(() => {});
        }
      } finally {
        this.loading = false;
      }
    },

    async loadAccount() {
      [this.signInOptions, { account: this.account, matches: this.matches }] = await Promise.all([
        api('/auth/options'), api('/auth/me'),
      ]);
    },

    get profileKey() { return `parflow:v1:tg:${telegramId}:${this.matchId}:profile`; },

    openCache(identity) {
      this.scope = `${identity}:${this.matchId}`;
      this.journal = new ScoreJournal(localStorage, this.scope);
      const cached = loadCache(`parflow:v1:${this.scope}:match`);
      if (cached?.id === this.matchId) this.accept(cached, true);
      this.updateQueue();
    },

    cacheMatch() {
      try { localStorage.setItem(`parflow:v1:${this.scope}:match`, JSON.stringify(this.match)); }
      catch { /* The edit journal handles quota and storage failures before changing scores. */ }
    },

    accept(data, initial = false) {
      const identity = telegramId ? `tg:${telegramId}:player:${data.viewer.id}` : `player:${data.viewer.id}`;
      const expectedScope = `${identity}:${data.id}`;
      if (this.scope !== expectedScope) {
        this.scope = expectedScope;
        this.journal = new ScoreJournal(localStorage, this.scope);
        this.updateQueue();
      } else if (this.match?.viewer.id === data.viewer.id) {
        for (const flight of data.flights) {
          const existing = this.match.flights.find(item => item.id === flight.id);
          for (const score of existing?.scores || []) {
            const index = flight.scores.findIndex(item => scoreCell(item) === scoreCell(score));
            if (index < 0) flight.scores.push(score);
            else if (flight.scores[index].version < score.version) flight.scores[index] = score;
          }
        }
      }
      if (telegramId) {
        try { localStorage.setItem(this.profileKey, JSON.stringify(data.viewer.id)); }
        catch { /* Online access still works when browser storage is unavailable. */ }
      }
      this.match = data;
      if (!data.flights.some(flight => flight.id === this.flightId)) {
        this.flightId = data.flights.find(flight => flight.player_ids.includes(data.viewer.id))?.id ?? data.flights[0]?.id ?? null;
      }
      if (initial && ['LIVE', 'SETTLED'].includes(data.status)) this.tab = 'scorecard';
      this.cacheMatch();
    },

    async refresh(initial = false) {
      const data = await api(`/matches/${this.matchId}`);
      this.accept(data, initial);
      if (data.single_flight) {
        try { await this.refreshFlightSetup(); } catch (error) {
          if (this.tab === 'lobby' && !this.personalFlight) throw error;
        }
      }
    },

    async reconnect() {
      if (!this.match || this.busy || this.syncing || !navigator.onLine) return;
      await this.flush();
      if (!this.match || this.busy || this.syncing || this.draft || this.rosterDraft) return;
      try { await this.refresh(); this.online = true; }
      catch (error) {
        if (!error.status) this.online = false;
        else if (error.status === 401) this.error = error.message;
      }
    },

    get player() { return this.match.viewer; },
    get playing() { return this.match.roster.filter(player => player.status === 'PLAYING'); },
    get flight() { return this.match.flights.find(flight => flight.id === this.flightId); },
    get holeInfo() { return this.match.holes[this.hole - 1]; },
    get ownStatus() { return this.match.roster.find(player => player.id === this.player.id)?.status; },
    get conflicts() { return this.queue.filter(item => item.blocked); },
    get syncLabel() {
      if (this.queue.length) return `Offline Queue (${this.queue.length})`;
      return this.online ? 'Synced' : 'Offline';
    },

    count(status) { return this.match.roster.filter(player => player.status === status).length; },
    name(id) { return this.match.roster.find(player => player.id === id)?.name || (id === this.player.id ? this.player.name : 'Player'); },
    initials(name) { return name.split(/\s+/).slice(0, 2).map(word => word[0]).join('').toUpperCase(); },
    dateLabel(value) {
      return new Intl.DateTimeFormat('en', { month: 'short', day: 'numeric', year: 'numeric', timeZone: 'UTC' })
        .format(new Date(value + 'T00:00:00Z'));
    },
    signed(value) { return value > 0 ? `+${value}` : value === 0 ? 'E' : String(value); },

    async change(path, method = 'POST', data) {
      if (this.busy) return false;
      this.busy = true; this.error = ''; this.notice = '';
      try { this.accept(await api(`/matches/${this.matchId}${path}`, method, data)); return true; }
      catch (error) { this.error = error.message; return false; }
      finally { this.busy = false; }
    },

    async addGuest() {
      if (await this.change('/guests', 'POST', { display_name: this.guestName })) {
        this.guestName = ''; this.guestOpen = false;
      }
    },

    async makeGuestLink(id) {
      try {
        this.guestBind = { id, ...(await api(`/groups/${this.match.group_id}/guests/${id}/bind`, 'POST')) };
      } catch (error) { this.error = error.message; }
    },

    openDraft() {
      const flights = this.match.flights;
      this.draft = {
        count: flights.length || this.match.suggested_sizes.length,
        assignments: Object.fromEntries(flights.flatMap(flight => flight.player_ids.map(id => [id, flight.number]))),
        keepers: Object.fromEntries(flights.map(flight => [flight.number, flight.scorekeeper_id])),
      };
    },
    async saveDraft() {
      const flights = Array.from({ length: this.draft.count }, (_, i) => ({
        player_ids: this.playing.filter(player => Number(this.draft.assignments[player.id]) === i + 1).map(player => player.id),
        scorekeeper_id: Number(this.draft.keepers[i + 1]) || this.player.id,
      }));
      if (await this.change('/flights', 'PUT', { flights })) this.draft = null;
    },

    canEdit(id) {
      return this.match.status === 'LIVE' && (this.player.organizer || id === this.player.id || this.flight.scorekeeper_id === this.player.id);
    },
    saved(flightId, playerId, hole) {
      return this.match.flights.find(flight => flight.id === flightId)?.scores
        .find(score => score.player_id === playerId && score.hole_number === hole);
    },
    strokes(playerId, hole, flightId = this.flightId) {
      const local = this.queue.findLast(item => item.data.flight_id === flightId && item.data.player_id === playerId &&
        item.data.hole_number === hole);
      return local?.data.strokes ?? this.saved(flightId, playerId, hole)?.strokes ?? null;
    },
    totals(playerId, flightId = this.flightId) {
      let gross = 0, par = 0, count = 0;
      for (const hole of this.match.holes) {
        const score = this.strokes(playerId, hole.hole_number, flightId);
        if (score === null) continue;
        gross += score; par += hole.par; count += 1;
      }
      return { gross, diff: gross - par, count };
    },
    get leaderboard() {
      return this.match.flights.flatMap(flight => flight.player_ids.map(id => ({
        id, flight: flight.name, name: this.name(id), ...this.totals(id, flight.id),
      }))).sort((a, b) => (b.count === 18) - (a.count === 18) || a.diff - b.diff || b.count - a.count || a.name.localeCompare(b.name));
    },

    updateQueue() { this.queue = this.journal?.list() || []; },
    record(playerId, strokes) {
      if (!this.canEdit(playerId)) return;
      const value = Math.max(1, Math.min(10000, strokes));
      if (this.strokes(playerId, this.hole) === value) return;
      const data = { flight_id: this.flightId, player_id: playerId, hole_number: this.hole, strokes: value };
      try {
        this.journal.enqueue(data, this.saved(this.flightId, playerId, this.hole)?.version || 0);
        this.updateQueue();
      } catch {
        this.error = 'This device could not save the score locally. Free up browser storage and try again.';
        return;
      }
      this.flush();
    },

    applyServerScore(score) {
      if (!score) return;
      const flight = this.match.flights.find(flight => flight.id === score.flight_id);
      if (!flight) return;
      const index = flight.scores.findIndex(saved => scoreCell(saved) === scoreCell(score));
      if (index < 0) flight.scores.push(score);
      else if (flight.scores[index].version <= score.version) flight.scores[index] = score;
      this.cacheMatch();
    },

    async flush() {
      if (!this.journal || this.syncing || !navigator.onLine) return;
      this.syncing = true;
      try {
        if (navigator.locks) await navigator.locks.request(this.journal.prefix, () => this.drain());
        else await this.drain();
      } finally {
        this.syncing = false;
        this.updateQueue();
      }
    },

    async drain() {
      const blocked = new Set();
      // Read the journal again after each batch to pick up scores tapped during a request.
      while (true) {
        const items = this.journal.list().filter(item => !blocked.has(scoreCell(item.data)));
        if (!items.length) break;
        for (const item of items) {
          const cell = scoreCell(item.data);
          if (blocked.has(cell)) continue;
          if (item.blocked) { blocked.add(cell); continue; }
          try {
            const result = await api(`/matches/${this.matchId}/scores`, 'POST', item.data);
            this.applyServerScore(result);
            this.journal.remove(item);
            this.updateQueue();
            this.online = true;
          } catch (error) {
            if (!error.status || error.status >= 500 || error.status === 429) { this.online = false; return; }
            if (error.status === 401) { this.error = error.message; return; }
            const conflict = error.detail?.code === 'score_conflict';
            if (conflict) this.applyServerScore(error.detail.current);
            this.journal.write({ ...item, blocked: error.message, conflict });
            blocked.add(cell);
          }
        }
      }
    },

    async resolve(item, reapply) {
      const entries = this.journal.forCell(item);
      if (!entries.length) return;
      try {
        if (reapply) {
          await this.refresh();
          if (this.match.status !== 'LIVE') throw new Error('This round is locked. The saved score remains official.');
          const data = { ...entries.at(-1).data };
          const version = this.saved(data.flight_id, data.player_id, data.hole_number)?.version || 0;
          // Persist the replacement before removing the edits it supersedes.
          const id = crypto.randomUUID();
          this.journal.write({ id, time: Date.now(), data: { ...data, operation_id: id, expected_version: version } });
        }
        for (const entry of entries) this.journal.remove(entry);
        this.updateQueue();
        await this.flush();
      } catch (error) { this.error = error.message; }
    },

    async finish() {
      await this.flush();
      if (this.queue.length) { this.error = 'Sync or resolve this device’s pending scores first.'; return; }
      if (await this.change('/finish')) {
        this.confirmation = null;
        await this.openBetTab('wallet');
      }
    },

    openMatchView(view) {
      window.scrollTo(0, 0);
      if (view === 'courses') return this.showCourses();
      if (['scorecard', 'bets', 'wallet'].includes(view)) return this.openBetTab(view);
      this.tab = view;
    },

    async showCourses() {
      this.tab = 'courses'; this.error = '';
      this.thresholds = this.match.handicap_thresholds ? { ...this.match.handicap_thresholds } : null;
      try { this.courses = await api(`/groups/${this.match.group_id}/courses`); }
      catch (error) { this.error = error.message; }
    },
    courseDraft(course) {
      if (course) this.editCourse = { id: course.editable ? course.id : null,
        name: course.editable ? course.name : '', is_active: course.is_active,
        holes: course.holes.map(({ par, is_give_2, is_give_4 }) => ({ par, is_give_2, is_give_4 })),
      };
      else this.editCourse = { name: '', is_active: true, holes: this.match.holes
        .map(({ par, is_give_2, is_give_4 }) => ({ par, is_give_2, is_give_4 })) };
    },
    async saveCourse() {
      const { id, ...course } = this.editCourse;
      try {
        await api(`/groups/${this.match.group_id}/courses${id ? '/' + id : ''}`, id ? 'PUT' : 'POST', course);
        this.editCourse = null;
        await this.showCourses();
        await this.refresh();
      } catch (error) { this.error = error.message; }
    },
    async saveThresholds() {
      try {
        await api(`/groups/${this.match.group_id}/handicap-thresholds`, 'PUT', this.thresholds);
        await this.refresh();
        this.error = ''; this.notice = 'Handicap thresholds saved.';
      } catch (error) { this.error = error.message; }
    },
    async createMatch() {
      try {
        const match = await api(`/groups/${this.match.group_id}/matches`, 'POST', this.matchForm);
        location.search = `?match=${match.id}`;
      } catch (error) { this.error = error.message; }
    },
    async emailLink() {
      try {
        await api('/auth/magic', 'POST', { email: this.email });
        this.notice = 'Check your email for a ParFlow sign-in link.';
      } catch (error) { this.error = error.message; }
    },
    async accountAction(action) {
      try {
        if (action === 'bind') this.bindUrl = (await api('/account/bind', 'POST')).url;
        if (action === 'unlink') { await api('/account/unlink', 'POST'); this.bindUrl = ''; await this.loadAccount(); }
        if (action === 'logout') { await api('/auth/logout', 'POST'); location.href = '/'; }
      } catch (error) { this.error = error.message; }
    },
    };
    return Object.defineProperties(state, { ...Object.getOwnPropertyDescriptors(bettingUI()),
      ...Object.getOwnPropertyDescriptors(flightUI()), ...Object.getOwnPropertyDescriptors(scorecardUI()) });
  });
});
