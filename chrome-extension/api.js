export async function request(session, path, method='GET', body) {
  const response = await fetch(session.api+'/tk-collection/'+path, {
    method, credentials:'omit', redirect:'error', signal:AbortSignal.timeout(90000),
    headers:{Authorization:'Bearer '+session.token,'Content-Type':'application/json'},
    body:body && JSON.stringify(body)
  })
  const data=await response.json()
  if (!response.ok) throw Object.assign(Error(typeof data.detail==='string' ? data.detail : 'ERP 拒绝提交，请检查图片和商品数据'),{authError:[401,403].includes(response.status)})
  return data
}
