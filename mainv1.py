from abc import ABC, abstractmethod
from turtle import title
from typing import Tuple

import base62
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

# 1. Domain Layer (Values Objects)


class CouponCode:

    def __init__(self, value: str):
        self._ensure_is_valid(value)
        self._value = value

    def _ensure_is_valid(self, value: str):
        if not value:
            raise ValueError("Cupon code cannot be empty")
        if len(value) > 7:
            raise ValueError("Cupon code must be at least 7 characters long")
        if not value.isalnum():
            raise ValueError("Cupon code must be alphanumeric")

    def __str__(self) -> str:
        return self._value


# 2. Service Layer (Interfaces & Strategies)


class SequenceGenerator(ABC):

    @abstractmethod
    def next_id(self) -> int:
        pass


class EncoderStrategy(ABC):

    @abstractmethod
    def encode(self, uid: int) -> str:
        pass

    @abstractmethod
    def decode(self, code: str) -> int:
        pass


class StandardBase62Strategy(EncoderStrategy):

    def encode(self, uid: int) -> str:
        return base62.encode(uid)

    def decode(self, code: str) -> int:
        try:
            return base62.decode(code)
        except ValueError:
            raise ValueError("Invalid base62 string")


# 3. Application Layer (Facede)


class CouponManager:

    def __init__(self, sequencer: SequenceGenerator, encoder: EncoderStrategy):
        self._sequencer = sequencer
        self._encoder = encoder

    def generate(self) -> CouponCode:
        next_uid = self._sequencer.next_id()

        encoded_string = self._encoder.encode(next_uid)

        return CouponCode(encoded_string)

    def validate(self, code_str: str) -> dict:
        try:
            coupon = CouponCode(code_str)

            original_id = self._encoder.decode(str(coupon))

            return {"valid": True, "original_id": original_id, "status": "verified via Math"}
        except ValueError as e:
            return {"valid": False, "error": str(e)}


# 4. Infrastructure Layer (Implementations)


class RedisMockSequencer(SequenceGenerator):
    def __init__(self):
        self._current = 10500

    def next_id(self) -> int:
        self._current += 1
        return self._current


# 5. FastAPI Setup


app = FastAPI(title="Coupon System")


# Configuration / Dependency Injection


class ResponseModel(BaseModel):
    coupon: str
    valid: bool = True
    metadata: dict


def get_simple_manager():
    "fabrica que monta a versão simples do manager(pybase62)"
    sequencer = RedisMockSequencer()
    encoder = StandardBase62Strategy()
    return CouponManager(sequencer, encoder)


@app.post("/generate/simple", response_model=ResponseModel)
def generate_coupon(manager: CouponManager = Depends(get_simple_manager)):

    code = manager.generate()

    return {"coupon": str(code), "valid": True, "metadata": {"strategy": "pybase62 (Pure Math)"}}
