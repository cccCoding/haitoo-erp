"""每日固定时间调度；旧配置仅作兼容读取，不再按小时间隔触发。"""
from datetime import timedelta

RENEW_TASK = 'promotion.flash_sale.renew'
DEFAULT_RENEW_TIMES = ['09:00', '21:00']


def daily_times(config, tasks=()):
    if config.get('times'):
        return sorted(config['times'])
    if RENEW_TASK in tasks or config.get('schedule_mode') == 'interval':
        return list(DEFAULT_RENEW_TIMES)
    return [config.get('time', '09:00')]


def daily_slots(local, times, days=(-1, 0, 1)):
    return sorted((local + timedelta(days=day)).replace(hour=int(value[:2]), minute=int(value[3:]), second=0, microsecond=0)
                  for day in days for value in times)


def maximum_gap(times):
    minutes = sorted(int(value[:2]) * 60 + int(value[3:]) for value in times)
    return max(b - a for a, b in zip(minutes, minutes[1:] + [minutes[0] + 1440])) / 60
