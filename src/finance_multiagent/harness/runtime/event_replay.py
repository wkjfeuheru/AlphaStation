def deliver(cursor, replay, live, lookup):
    frames = []
    delivered = set()
    for item in replay:
        if item["seq"] <= cursor or item["seq"] in delivered:
            continue
        frames.append(dict(item))
        delivered.add(item["seq"])
        cursor = item["seq"]
    for item in live:
        if not item["persistent"]:
            token = dict(item)
            token.pop("id", None)
            frames.append(token)
            continue
        seq = item["seq"]
        if seq in delivered or seq <= cursor:
            continue
        while cursor + 1 < seq:
            missing = lookup(cursor + 1)
            if missing is None:
                break
            frames.append(dict(missing))
            delivered.add(missing["seq"])
            cursor = missing["seq"]
        if seq == cursor + 1:
            frames.append(dict(item))
            delivered.add(seq)
            cursor = seq
    return frames, cursor
