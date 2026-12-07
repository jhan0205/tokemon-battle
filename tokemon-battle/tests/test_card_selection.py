"""Selected collection cards toggle off and persist their empty starting slot."""

import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient


def test_collection_card_selection(app_main):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required to exercise the browser JavaScript")
    html = TestClient(app_main.app).get("/").text
    script = html.split("<script>", 1)[1].split("</script>", 1)[0]
    storage = script[script.index("const PICKS_KEY =") : script.index("function setMons(")]
    bindings = script[script.index("function bindCards(") : script.index("async function pack(")]
    checks = r"""
const assert = require('node:assert/strict');
const BRING_MAX = 6;
const me = {mons: Array.from({length: 7}, (_, i) => ({uid: `mon-${i}`}))};
const keyOf = m => m.uid;
const bringN = () => 6;
const saved = new Map();
const localStorage = {getItem: k => saved.get(k), setItem: (k, v) => saved.set(k, v)};
let slots = [0, 1, 2, 3, 4, 5], picks = [...slots], focusIdx = null;
let detailEdit = false, detailDraft = null, message = '', renders = 0, favorites = 0;
const cards = me.mons.map((_, i) => ({dataset: {i}, getBoundingClientRect: () => ({top: 100})}));
const star = {dataset: {fav: 1}};
const app = {
  querySelectorAll: selector => selector === '.card' ? cards : [star],
  querySelector: () => null,
};
const document = {getElementById: () => null};
const window = {scrollBy: () => {}, innerHeight: 900};
const bindDetailMoves = () => {};
const toggleFav = () => { favorites++; };
const refreshGrid = () => {};
const renderSetup = () => { renders++; bindCards(); };
const setErr = text => { message = text; };
bindCards();

// A full team can lose a member by clicking its collection card.
cards[2].onclick();
assert.deepEqual(slots, [0, 1, null, 3, 4, 5]);
assert.deepEqual(picks, [0, 1, 3, 4, 5]);
assert.deepEqual(savedSlots(me.mons), slots);
assert.equal(message, '');
assert.equal(focusIdx, 2);  // Details remain available after deselecting.
assert.equal(renders, 1);

// Clicking again restores the first empty slot and its persisted order.
cards[2].onclick();
assert.deepEqual(slots, [0, 1, 2, 3, 4, 5]);
assert.deepEqual(picks, slots);
assert.deepEqual(savedSlots(me.mons), slots);

// A different card cannot displace a full team.
cards[6].onclick();
assert.deepEqual(slots, [0, 1, 2, 3, 4, 5]);
assert.match(message, /빈칸이 없어요/);

// Replacing a selected member keeps every other slot in place.
cards[1].onclick();
cards[6].onclick();
assert.deepEqual(slots, [0, 6, 2, 3, 4, 5]);
assert.deepEqual(savedSlots(me.mons), slots);
assert.equal(message, '');

// Favorite controls stop the card click, leaving the selected team intact.
let stopped = false, prevented = false;
star.onclick({stopPropagation: () => { stopped = true; }, preventDefault: () => { prevented = true; }});
assert.ok(stopped && prevented);
assert.equal(favorites, 1);
assert.deepEqual(slots, [0, 6, 2, 3, 4, 5]);

// Removing every selected card persists an empty team rather than defaulting it.
for (const i of [...picks]) cards[i].onclick();
assert.deepEqual(picks, []);
assert.deepEqual(slots, Array(6).fill(null));
assert.deepEqual(savedSlots(me.mons), slots);
"""
    result = subprocess.run([node, "-e", storage + bindings + checks], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
