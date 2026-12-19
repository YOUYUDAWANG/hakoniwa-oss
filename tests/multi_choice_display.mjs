import assert from 'node:assert/strict';
import { ordinaryChoice, visibleMultiChoice, boundedChoiceDisplay } from '../hakoniwa/static/space/converse-core.js';
const shared = '内部标识'.repeat(22);
const options = [
  {value: shared + '1', label: '按这个做', description: '只查，不发送'},
  {value: shared + '2', label: '按这个做', description: '仅保存本地草稿'},
  {value: 'validate', label: '附上核对依据'},
];
assert.equal(visibleMultiChoice(options, [options[0].value, 'validate'], true), '按这个做〔选项说明：只查，不发送〕、附上核对依据');
assert.equal(visibleMultiChoice(options, [options[1].value, 'validate'], true), '按这个做〔选项说明：仅保存本地草稿〕、附上核对依据');
assert.equal(visibleMultiChoice(options, [options[0].value, '我亲自写的补充'], true), '按这个做〔选项说明：只查，不发送〕、我亲自写的补充');
assert.equal(ordinaryChoice({}), true);
for (const bound of [{t3_target:{phase:'question'}}, {relayed_consent_id:'confirmed'}]) {
  assert.equal(ordinaryChoice(bound), false);
  assert.equal(visibleMultiChoice(options, [options[1].value, 'validate'], ordinaryChoice(bound)), '按这个做、附上核对依据');
}
assert.equal(boundedChoiceDisplay('限'.repeat(160), 160, '共 2 项，详见回答').length, 160);
assert.equal(boundedChoiceDisplay('限'.repeat(161), 160, '共 2 项，详见回答'), '共 2 项，详见回答');
console.log('ordinary multi choice display ok');
