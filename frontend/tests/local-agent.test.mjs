import test from 'node:test'
import assert from 'node:assert/strict'
import {healthState,probeLocalAgent,LOCAL_AGENT_URL,localAgentUrl,localInstallIdentity} from '../src/hub/local-agent.ts'

test('probe selects the port for the configured ERP environment',()=>{
  for (const host of ['localhost','127.0.0.1','[::1]']) assert.equal(localAgentUrl(`http://${host}:8001`),'http://127.0.0.1:45680')
  for (const url of ['https://api.haitorok.com','https://localhost.example.com','']) assert.equal(localAgentUrl(url),'http://127.0.0.1:45679')
})

test('local probe requires Agent marker and protocol, not a cloud heartbeat',()=>{
  assert.equal(healthState({status:'ready',application:'haitoo-hub-agent',protocol:5,mode:'connector'}),'ready')
  assert.equal(healthState({status:'ready'}),'legacy')
  assert.equal(healthState({status:'ready',application:'haitoo-hub-agent',protocol:5}),'legacy')
  assert.equal(healthState({online:true}),'unreachable')
})
test('probe never sends ERP credentials to loopback and validates HTTP response',async()=>{
  const result=await probeLocalAgent(undefined,async(url,options)=>{
    assert.equal(url,`${LOCAL_AGENT_URL}/health`)
    assert.equal(options.credentials,'omit');assert.equal(options.headers,undefined)
    assert.equal(options.redirect,'error')
    return new Response(JSON.stringify({status:'ready',application:'haitoo-hub-agent',protocol:5,mode:'connector'}))
  })
  assert.equal(result,'ready')
  assert.equal(await probeLocalAgent(undefined,async()=>new Response('{}',{status:503})),'unreachable')
  assert.equal(await probeLocalAgent(undefined,async()=>{throw new TypeError('refused')}),'unreachable')
})
test('probe can be cancelled when page is unmounted',async()=>{
  const abort=new AbortController();abort.abort()
  assert.equal(await probeLocalAgent(abort.signal,async(_,options)=>{
    assert.equal(options.signal.aborted,true);throw new DOMException('aborted','AbortError')
  }),'unreachable')
})
test('local device identification fails closed for old, malformed or unavailable connectors',async()=>{
  const identity='00000000-0000-0000-0000-000000000001'
  const health={status:'ready',application:'haitoo-hub-agent',protocol:5,mode:'connector'}
  const request=body=>async(_,options)=>{
    assert.equal(options.credentials,'omit')
    assert.equal(options.headers,undefined)
    return new Response(JSON.stringify(body))
  }
  assert.equal(await localInstallIdentity(undefined,request({...health,install_uuid:identity})),identity)
  for(const body of [health,{...health,install_uuid:'bad'},{install_uuid:identity}])assert.equal(await localInstallIdentity(undefined,request(body)),null)
  assert.equal(await localInstallIdentity(undefined,async()=>{throw Error('offline')}),null)
})
