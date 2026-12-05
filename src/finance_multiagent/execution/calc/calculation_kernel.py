"""Deterministic decimal arithmetic, also shipped verbatim to the isolated sandbox."""

from decimal import Decimal, localcontext
from functools import reduce
from operator import mul


def evaluate(operation, values):
    with localcontext() as ctx:
        ctx.prec = 34
        nums = [Decimal(x) for x in values]
        if not nums or (operation in {"subtract", "divide", "percent_change"} and len(nums) != 2):
            raise ValueError("invalid operand count")
        if operation == "add":
            value = sum(nums)
        elif operation == "subtract":
            value = nums[0] - nums[1]
        elif operation == "multiply":
            value = reduce(mul, nums)
        elif operation == "divide":
            value = nums[0] / nums[1]
        elif operation == "mean":
            value = sum(nums) / len(nums)
        elif operation == "percent_change":
            value = (nums[1] - nums[0]) / nums[0] * 100
        else:
            raise ValueError("unknown arithmetic operation")
        return format(value.normalize(), "f") if value else "0"
