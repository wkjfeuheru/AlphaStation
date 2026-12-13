def material(entity='600519.SH', current='120', base='100'):
    # Explicit synthetic financial metadata, never a substitute for live evidence.
    columns = []
    row = {'股票代码': entity}
    for year, value in [('2025', current), ('2024', base)]:
        key = f'归属于母公司所有者的净利润[{year}1231]'
        row[key] = value
        columns.append({'key': key, 'index_name': '归属于母公司所有者的净利润',
                        'timestamp': year+'1231', 'unit': '元', 'currency': 'CNY',
                        'consolidation': 'consolidated', 'accounting_basis': 'CAS', 'window': 'annual'})
    return {'columns': columns, 'datas': [row]}


def request(*companies):
    return {'current_period': '2025', 'base_period': '2024', 'window': 'annual',
            'companies': [{'entity': name, 'input_refs': [ref]} for name, ref in companies]}


