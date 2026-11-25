// 「回到上一层」的纯顺序：不启浏览器。页面历史、谁先被关掉，都在这里钉死。
import assert from 'node:assert/strict';
import { chooseBackStep, isTypingTarget, keysShouldYieldToTyping, notePostureChange, retreatPosture } from '../hakoniwa/static/space/space-back.js';

let stack = [];
stack = notePostureChange(stack, 'desk', 'music');
stack = notePostureChange(stack, 'music', 'talk');
assert.deepEqual(stack, ['desk', 'music']);

let step = retreatPosture(stack, 'talk');
assert.equal(step.next, 'music');
stack = notePostureChange(step.stack, 'talk', 'music', false);
assert.deepEqual(stack, ['desk']);
step = retreatPosture(stack, 'music');
assert.equal(step.next, 'desk');
stack = notePostureChange(step.stack, 'music', 'desk', false);
assert.deepEqual(stack, []);
assert.equal(retreatPosture(stack, 'desk').next, null);
assert.equal(retreatPosture([], 'music').next, null);

stack = notePostureChange([], 'desk', 'economy');
stack = notePostureChange(stack, 'economy', 'projects');
assert.equal(retreatPosture(stack, 'projects').next, 'economy');
assert.notEqual(retreatPosture(stack, 'projects').next, 'desk');

assert.deepEqual(notePostureChange(['desk', 'music'], 'talk', 'desk'), []);
assert.deepEqual(notePostureChange(['desk'], 'music', 'music'), ['desk']);
assert.deepEqual(retreatPosture(['music'], 'desk'), { stack: ['music'], next: null });

assert.equal(isTypingTarget(null), false);
assert.equal(isTypingTarget({ tagName: 'TEXTAREA' }), true);
assert.equal(isTypingTarget({ tagName: 'INPUT', type: 'text' }), true);
assert.equal(isTypingTarget({ tagName: 'INPUT', type: 'search' }), true);
assert.equal(isTypingTarget({ tagName: 'INPUT', type: 'range' }), false);
assert.equal(isTypingTarget({ tagName: 'INPUT', type: 'file' }), false);
assert.equal(isTypingTarget({ tagName: 'SELECT' }), true);
assert.equal(isTypingTarget({ tagName: 'DIV', isContentEditable: true }), true);
assert.equal(isTypingTarget({ tagName: 'BUTTON' }), false);
assert.equal(keysShouldYieldToTyping({ isComposing: true, target: { tagName: 'BODY' } }), true);
assert.equal(keysShouldYieldToTyping({ keyCode: 229, target: { tagName: 'BODY' } }), true);
assert.equal(keysShouldYieldToTyping({ target: { tagName: 'TEXTAREA' } }), true);
assert.equal(keysShouldYieldToTyping({ target: { tagName: 'BUTTON' } }), false);

const base = { stack: ['desk'], current: 'music' };
assert.equal(chooseBackStep({ ...base, capturing: true, dialog: true, menu: true }), 'capture');
assert.equal(chooseBackStep({ ...base, dialog: true, menu: true, speak: true }), 'dialog');
assert.equal(chooseBackStep({ ...base, popover: true, menu: true }), 'popover');
assert.equal(chooseBackStep({ ...base, menu: true, speak: true, musicLayer: true }), 'menu');
assert.equal(chooseBackStep({ ...base, drawer: true, speak: true }), 'drawer');
assert.equal(chooseBackStep({ ...base, speak: true, typing: true, musicLayer: true }), 'speak');
assert.equal(chooseBackStep({ typing: true, musicLayer: true, stack: ['desk'], current: 'economy' }), 'typing');
assert.equal(chooseBackStep({ ...base, musicLayer: true }), 'music');
// 2026-11-16：看图鉴赏开着时 Esc 先关鉴赏，不退到上一页
assert.equal(chooseBackStep({ stack: ['desk'], current: 'gallery', galleryLayer: true }), 'gallery');
assert.equal(chooseBackStep({ stack: ['desk'], current: 'gallery' }), 'retreat');
assert.equal(chooseBackStep({ stack: ['desk'], current: 'gallery', galleryLayer: true, typing: true }), 'typing');
assert.equal(chooseBackStep({ stack: ['desk', 'music'], current: 'talk' }), 'retreat');
assert.equal(chooseBackStep({ stack: ['desk'], current: 'desk' }), 'none');
assert.equal(chooseBackStep({ stack: [], current: 'calendar' }), 'none');

console.log('ok space back logic');
