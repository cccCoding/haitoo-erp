"""MY 秒杀插件入口模板，可覆盖连接器内置同步与续期实现；不自动加载此模板。"""
from plugins.flash_sales import renew_flash_sales, collect_flash_sales

CAPABILITIES = {'promotion.flash_sale.renew':['MY'],'promotion.flash_sale.collect':['MY']}
