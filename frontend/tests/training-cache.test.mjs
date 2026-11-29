import { execFileSync } from 'node:child_process';
import test from 'node:test';
test('training receipts and offline drafts stay with their own attempt',()=>{
 const code=`import assert from 'node:assert/strict';
 const memory=new Map(); let attempt='attempt-one';
 global.window={localStorage:{getItem:k=>memory.get(k)||null,setItem:(k,v)=>memory.set(k,v),removeItem:k=>memory.delete(k)}};
 global.sessionStorage={getItem:()=>attempt};
 const receipts=await import('./lib/receipt.js');const drafts=await import('./lib/offlineDrafts.js');
 receipts.saveLastReceipt({id:1,order_no:'Practice one'},{ownerId:1,registerId:1});
 drafts.saveOfflineDraft({cart:[{name:'Practice one'}]},{ownerId:1,registerId:1});
 attempt='attempt-two';assert.equal(receipts.loadLastReceipt({ownerId:1,registerId:1}),null);
 assert.equal(drafts.listOfflineDrafts({ownerId:1,registerId:1}).length,0);
 attempt='attempt-one';assert.equal(receipts.loadLastReceipt({ownerId:1,registerId:1}).order_no,'Practice one');
 assert.equal(drafts.listOfflineDrafts({ownerId:1,registerId:1}).length,1);`;
 execFileSync(process.execPath,['--input-type=module','-e',code],{cwd:new URL('..',import.meta.url),env:{...process.env,NEXT_PUBLIC_POS_TRAINING:'1'},stdio:'pipe'});
});
