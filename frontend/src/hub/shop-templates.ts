export type ShopTemplate = {id:number; name:string; auto_match:boolean}
export type ShopTemplateSettings = {
  status:'ready'|'needs_profile'|'unsupported'; templates:ShopTemplate[]
}
export type SkuTemplate = Pick<ShopTemplate, 'id'|'name'> & {source:'fixed'|'automatic'}
type PreviewKind = 'added'|'changed'|'removed'|'retained'
export type ShopTemplatePreview = {
  version:string; total:number; page_size:number; counts:Partial<Record<PreviewKind|'unmatched',number>>;
  rows:{seller_sku:string; kind:PreviewKind; reason:'fixed'|'unclassified'|'longer_name'|null; before:SkuTemplate|null; after:SkuTemplate|null}[]
}
