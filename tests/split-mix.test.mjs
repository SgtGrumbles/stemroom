import test from 'node:test';
import assert from 'node:assert/strict';
import { computeGains } from '../web/js/mix.js';

const song = {stems:[{id:'lead'}, {id:'backing',replacedBy:['backing_harmony','backing_other']},
  {id:'backing_harmony',parent:'backing'}, {id:'backing_other',parent:'backing'}, {id:'drums'}]};

test('lead and linked harmony go to the guide bus, everything else to the song bus', () => {
  const g = computeGains(song, {}, {guide:.15, backing:true});
  assert.equal(g.lead.bus, 'guide');
  assert.equal(g.backing_harmony.bus, 'guide');
  assert.equal(g.backing_other.bus, 'song');
  assert.equal(g.drums.bus, 'song');
  const unlinked = computeGains(song, {stems:{backing_harmony:{followLead:false}}}, {guide:.15});
  assert.equal(unlinked.backing_harmony.bus, 'song');
});
test('split sends the guide at full Studio level, ignoring the Guide vocal slider', () => {
  const mix = {stems:{lead:{vol:.8}}};
  for (const guide of [0, .15, 1]) {
    const g = computeGains(song, mix, {guide, backing:true}, {split:true});
    assert.equal(g.lead.gain, .8);
    assert.equal(g.backing_harmony.gain, .8);
    assert.equal(g.drums.gain, 1);
  }
  assert.equal(computeGains(song, {stems:{lead:{mute:true}}}, {guide:1}, {split:true}).lead.gain, 0);
  assert.equal(computeGains(song, {}, {guide:1, backing:false}, {split:true}).backing_other.gain, 0);
});
test('a karaoke-ready track is all song', () => {
  const g = computeGains({stems:[{id:'track'}]}, {}, {guide:.15}, {split:true});
  assert.deepEqual([g.track.bus, g.track.gain], ['song', 1]);
});
