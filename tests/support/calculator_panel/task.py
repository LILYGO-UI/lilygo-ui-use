"""Multiplications that the Calculator can display without rounding to scientific notation."""
import re
from dataclasses import dataclass

SCENARIO = 'calculator-roundtrip'
OPERAND = r'(?:0|[1-9][0-9]{0,7})'


@dataclass(frozen=True)
class Multiplication:
    first: str
    second: str

    def __post_init__(self):
        for value in (self.first, self.second):
            if not isinstance(value, str) or not re.fullmatch(OPERAND, value):
                raise ValueError('两个因数须为 1 至 8 位十进制非负整数，多位数不能以 0 开头')
        if int(self.first) * int(self.second) >= 10**12:
            raise ValueError('计算器会把超过 12 位的乘积显示为科学计数法，请缩小因数')

    @classmethod
    def parse(cls, text):
        match = re.fullmatch(rf'\s*({OPERAND})\s*[×xX*]\s*({OPERAND})\s*=?\s*', text)
        if not match:
            raise ValueError('请输入整数乘法，例如 5 × 29')
        return cls(*match.groups())

    @property
    def expression(self):
        return self.first + '×' + self.second

    @property
    def result(self):
        return str(int(self.first) * int(self.second))

    @property
    def keys(self):
        return self.expression + '='

    @property
    def states(self):
        states = [('', '0')]
        for end in range(1, len(self.first) + 1):
            prefix = self.first[:end]
            states.append((prefix, prefix))
        states.append((self.first + '×', self.first))
        for end in range(1, len(self.second) + 1):
            prefix = self.second[:end]
            states.append((self.first + '×' + prefix, str(int(self.first) * int(prefix))))
        states.append((self.keys, self.result))
        return states

    def description(self):
        return dict(first=self.first, second=self.second, expression=self.expression, result=self.result)
