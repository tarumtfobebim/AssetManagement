import test from 'node:test';
import assert from 'node:assert/strict';
import { configureRooms, effectiveRoom, resolveRoom, roomCompatibility, roomFilterWarning, roomRecommended, locationFilterKey } from '../src/room-resolution.js';
configureRooms([
  { modelKey: 'black', displayName: 'Black', locations: ['Black Box, D108C', 'Black Box, D108C, BIM Centre', 'BIM Centre, D108C, Black Box'] },
  { modelKey: 'white', displayName: 'White', locations: ['BIM Centre, D108G, White Box', 'White Box, D108G, BIM Centre Room'] },
  { modelKey: 'research', displayName: 'Research', locations: ['Research Room, D108B, BIM Centre', 'BIM Centre, D108B, Research Room'] },
  { modelKey: 'foyer', displayName: 'Foyer', locations: ['BIM Centre, D108, Foyer'] }
]);
test('rooms use exact components and reject conflicts', () => {
  for (const [text, expected] of [['Black Box, D108C, BIM Centre','black'], ['BIM Centre, D108C, Black Box','black'], ['BIM Centre, D108G, White Box','white'], ['White Box, D108G, BIM Centre Room','white'], ['Research Room, D108B, BIM Centre','research'], ['BIM Centre, D108B, Research Room','research'], ['BIM Centre, D108, Foyer','foyer'], ['D108C',null], ['D108',null], ['Black Box, D108G',null], ['Black Box extended',null], ['',null]]) assert.equal(resolveRoom(text), expected);
  assert.equal(roomCompatibility('foyer', 'Black Box, D108C'), 'mismatch');
});
test('room warnings appear only when matching cannot be confirmed', () => {
  assert.equal(roomFilterWarning(null, '', 'ready'), '');
  assert.equal(roomFilterWarning(null, 'building', 'ready'), '');
  assert.equal(roomFilterWarning(null, 'black', 'ready'), '');
  assert.match(roomFilterWarning('new room', '', 'ready'), /cannot be confirmed/);
  assert.match(roomFilterWarning(null, '', 'unavailable'), /unavailable/);
  assert.equal(roomFilterWarning('new room', '', 'loading'), '');
});
test('active element takes priority over model and overview does not select a room', () => {
  assert.equal(effectiveRoom('black', 'foyer'), 'black');
  assert.equal(effectiveRoom(null, 'white'), 'white');
  assert.equal(effectiveRoom(null, 'building'), null);
  assert.equal(effectiveRoom('building', 'black'), null);
  assert.equal(effectiveRoom(null, ''), null);
});
test('automatic recommendations are visible hints, never validated pairings', () => {
  configureRooms([{ modelKey: 'Room One', displayName: 'Room One', locations: ['Room One, Level'], recommendedLocations: ['One Area, Level'] }]);
  assert.equal(roomCompatibility('Room One', 'Room One, Level'), 'same');
  assert.equal(roomRecommended('Room One', 'One Area, Level'), true);
  assert.equal(roomCompatibility('Room One', 'One Area, Level'), 'unknown');
  assert.equal(locationFilterKey('One Area, Level'), 'location:One Area, Level');
});
