// What a plugin adds to the page: a card kind of its own, a command, two settings, a row of the card menu and a badge.
// Everything goes through `fv`; there is no page to reach. `plugin new --kind page` starts a plugin with this file.
FreeVideo.registerExtension({
  api: 1,
  setup(fv) {
    fv.settings.add([
      { key: 'step', type: 'number', label: { en: 'Step', zh: '每次加' }, default: 1, min: 1, max: 10 },
      { key: 'badge', type: 'toggle', label: { en: 'Show the count on the card head', zh: '在卡片标题旁显示计数' }, default: false },
    ]);

    // A card that counts: its count is kept in the card's settings, so it is saved with the canvas and undone like any change.
    const type = fv.cards.type({
      name: 'tally',
      label: { en: 'Counter', zh: '计数器' },
      hint: { en: 'Counts up and down', zh: '加一减一地计数' },
      settings: { count: 0 },
      // What the card shows, as fv.ui nodes: FreeVideo draws them, and calls view again when the card changes.
      view({ card, update }) {
        const count = Number(card.settings.count) || 0;
        // The step as it is set at the press (a setting changed since this was drawn counts at once).
        const step = () => Number(fv.settings.get('step')) || 1;
        return fv.ui.row([
          fv.ui.button({ label: '−', aria: { en: 'Count down', zh: '减' }, on: () => update({ count: count - step() }) }),
          fv.ui.text(String(count)),
          fv.ui.button({ label: '+', aria: { en: 'Count up', zh: '加' }, kind: 'fill', on: () => update({ count: count + step() }) }),
        ], { gap: 's', align: 'center' });
      },
    });

    fv.commands.add([{ id: 'add', label: { en: 'Add a counter card', zh: '添加计数器卡片' }, keywords: ['counter', 'tally'],
      run: () => fv.canvas.add({ type, settings: { count: 0 } }) }]);

    fv.menus.card(card => card.type !== type ? [] : [
      { id: 'reset', label: { en: 'Reset the count', zh: '计数归零' }, run: () => fv.canvas.update(card.id, { settings: { count: 0 } }) },
    ]);

    fv.cards.badge(card => card.type === type && fv.settings.get('badge') === true ? String(Number(card.settings.count) || 0) : null);
  },
});
