function scoreCell(edit) {
  return [edit.flight_id, edit.player_id, edit.hole_number].join(':');
}

class ScoreJournal {
  constructor(storage, scope) {
    this.storage = storage;
    this.prefix = `parflow:v1:${scope}:edit:`;
    this.lastTime = 0;
  }

  list() {
    return Object.keys(this.storage).filter(key => key.startsWith(this.prefix))
      .map(key => JSON.parse(this.storage.getItem(key) || 'null')).filter(Boolean)
      .sort((a, b) => a.time - b.time || a.id.localeCompare(b.id));
  }

  write(item) {
    this.storage.setItem(this.prefix + item.id, JSON.stringify(item));
  }

  enqueue(change, savedVersion) {
    const queue = this.list();
    const previous = queue.filter(item => scoreCell(item.data) === scoreCell(change)).at(-1);
    const id = crypto.randomUUID();
    this.lastTime = Math.max(Date.now(), this.lastTime + 1, (queue.at(-1)?.time || 0) + 1);
    this.write({
      id, time: this.lastTime, data: {
        ...change, operation_id: id,
        expected_version: previous ? previous.data.expected_version + 1 : savedVersion,
      },
    });
  }

  remove(item) {
    this.storage.removeItem(this.prefix + item.id);
  }

  forCell(item) {
    return this.list().filter(entry => scoreCell(entry.data) === scoreCell(item.data));
  }
}

if (typeof module !== 'undefined') module.exports = { ScoreJournal, scoreCell };
