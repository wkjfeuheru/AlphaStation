from finance_multiagent.shared.errors import DomainError


def release_result(record, writer):
    try:
        provenance_id = writer(record)
    except DomainError:
        raise
    except Exception as error:
        raise DomainError("internal_error", "溯源写入失败，未经记录的结果不能作为已验证来源返回") from error
    if not provenance_id:
        raise DomainError("internal_error", "溯源写入失败，未经记录的结果不能作为已验证来源返回")
    return {**record, "provenance_id": provenance_id}
