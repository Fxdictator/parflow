function flightUI() {
  return {
    directoryProfile: null, friendList: [], flightList: [], flightCourses: [],
    directoryTab: 'flights', flightForm: null, profileName: '', friendVia: 'TELEGRAM_ID',
    friendValue: '', directoryBusy: false, personalFlight: null, rosterDraft: null,
    flightGuestName: '', flightFocus: null,

    openDirectoryTab(tab) {
      window.scrollTo(0, 0);
      this.directoryTab = tab;
    },

    async loadDirectory() {
      try {
        this.directoryProfile = await api('/profile');
      } catch (error) {
        if (error.status === 401) return;
        throw error;
      }
      this.profileName = this.directoryProfile.name;
      const [home, friends] = await Promise.all([api('/flights'), api('/friends')]);
      this.flightList = home.flights;
      this.flightCourses = home.courses;
      this.friendList = friends;
    },
    async directoryAction(action) {
      if (this.directoryBusy) return;
      this.directoryBusy = true;
      this.error = ''; this.notice = '';
      try { await action(); }
      catch (error) { this.error = error.message; }
      finally { this.directoryBusy = false; }
    },
    newFlightForm() {
      const date = new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Yangon', year: 'numeric',
        month: '2-digit', day: '2-digit' }).format(new Date());
      this.flightForm = { title: '', scheduled_date: date, course_id: this.flightCourses[0]?.id };
    },
    async createPersonalFlight() {
      await this.directoryAction(async () => {
        const flight = await api('/flights', 'POST', this.flightForm);
        this.flightForm = null;
        await this.openPersonalFlight(flight.id);
      });
    },
    async openPersonalFlight(id) {
      const setup = await api(`/flights/${id}`);
      const switching = this.matchId !== setup.match_id;
      this.matchId = setup.match_id;
      this.flightFocus = id;
      this.personalFlight = setup;
      this.rosterDraft = null;
      this.tab = 'lobby';
      if (switching) this.match = null;
      this.betData = null;
      this.betSection = 'props';
      this.flightId = id;
      this.hole = 1;
      this.confirmation = null;
      window.history.replaceState(null, '', `/?flight=${id}`);
      if (telegramId) {
        try { localStorage.setItem(`parflow:tg:${telegramId}:flight:${id}`, JSON.stringify(setup.match_id)); }
        catch { /* Existing in-memory navigation works without browser storage. */ }
      }
      await this.refresh(true);
      await this.flush();
      if (this.tab === 'scorecard') await this.loadBets({ quiet: true });
    },
    async goFlightHome(tab = 'flights') {
      this.match = null;
      this.matchId = null;
      this.flightFocus = null;
      this.personalFlight = null;
      this.rosterDraft = null;
      this.directoryTab = tab;
      this.scope = null;
      this.journal = null;
      this.queue = [];
      window.history.replaceState(null, '', '/');
      await this.directoryAction(async () => {
        if (!telegramData) await this.loadAccount();
        await this.loadDirectory();
      });
    },
    async refreshFlightSetup() {
      const id = this.match?.flights[0]?.id;
      if (this.match?.single_flight && id && !this.rosterDraft) this.personalFlight = await api(`/flights/${id}`);
    },
    async refreshFriends() { this.friendList = await api('/friends'); },
    async connectFriend() {
      await this.directoryAction(async () => {
        const friend = await api('/friends', 'POST', { via: this.friendVia, value: this.friendValue });
        this.friendValue = '';
        this.notice = friend.name + ' was added to Friends.';
        await this.refreshFriends();
      });
    },
    async removeFriend(id) {
      await this.directoryAction(async () => {
        await api(`/friends/${id}`, 'DELETE');
        await this.refreshFriends();
      });
    },
    async lookupContact(kind) {
      await this.directoryAction(async () => {
        const { url } = await api('/friends/contact-request', 'POST', { kind });
        if (telegram?.openTelegramLink) telegram.openTelegramLink(url);
        else window.open(url, '_blank', 'noopener');
        this.notice = 'Finish in Telegram, then refresh this page to see the change.';
      });
    },
    async saveProfile() {
      await this.directoryAction(async () => {
        await api('/profile', 'PATCH', { display_name: this.profileName });
        this.directoryProfile = await api('/profile');
        this.notice = 'Profile saved.';
      });
    },
    async disablePhone() {
      await this.directoryAction(async () => {
        await api('/profile/phone-discovery', 'DELETE');
        this.directoryProfile = await api('/profile');
        this.notice = 'Phone lookup is off.';
      });
    },
    get availableFlightFriends() {
      return this.friendList.filter(friend => !this.rosterDraft?.some(member => member.user_id === friend.id));
    },
    async editPersonalRoster() {
      await this.directoryAction(async () => {
        await this.refreshFriends();
        this.rosterDraft = this.personalFlight.players.map(player => ({ ...player }));
      });
    },
    addFriendSlot(friend) {
      if (this.rosterDraft.length >= 6) return;
      this.rosterDraft.push({ ...friend, user_id: friend.id, team: 'NONE', captain: false, scorekeeper: false });
    },
    async savePersonalRoster() {
      await this.directoryAction(async () => {
        const players = this.rosterDraft.map(({ user_id, team, captain, scorekeeper }) => (
          { user_id, team, captain, scorekeeper }
        ));
        this.personalFlight = await api(`/flights/${this.flightId}/roster`, 'PUT', { players });
        this.rosterDraft = null;
        await this.refresh();
        this.notice = 'Flight roster saved.';
      });
    },
    setCaptain(row) {
      const selected = !row.captain;
      for (const member of this.rosterDraft) if (member.team === row.team) member.captain = false;
      row.captain = selected;
    },
    setKeeper(id) {
      for (const member of this.rosterDraft) member.scorekeeper = member.user_id === id;
    },
    async addPersonalGuest() {
      await this.directoryAction(async () => {
        this.personalFlight = await api(`/flights/${this.flightId}/guests`, 'POST', { display_name: this.flightGuestName });
        this.flightGuestName = '';
        await this.refresh();
      });
    },
    async addFlightFriend(id) {
      await this.directoryAction(async () => {
        await api(`/flights/${this.flightId}/friends/${id}`, 'POST');
        await this.refreshFlightSetup();
        this.notice = 'Friend added.';
      });
    },
    async shareFlight(url) {
      if (url && telegram?.openTelegramLink) {
        telegram.openTelegramLink('https://t.me/share/url?url=' + encodeURIComponent(url));
        return;
      }
      await this.directoryAction(async () => {
        const link = url || new URL(`/?flight=${this.flightId}`, location.origin).href;
        await navigator.clipboard.writeText(link);
        this.notice = 'Flight link copied.';
      });
    },
    avgStroke(player) { return player.average_stroke === null || player.average_stroke === undefined ?
      'Avg —' : `Avg ${player.average_stroke}`; },
  };
}
