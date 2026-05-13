from statistics import mean


def summarize(values):
    return {
        'count': float(len(values)),
        'sum': float(sum(values)),
        'mean': round(mean(values), 3),
    }
