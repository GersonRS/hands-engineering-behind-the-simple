import logging
import os
from abc import ABC, abstractmethod
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Tuple

# Bibliotecas solicitadas
import base62  # pybase62 package uses 'base62' as import name
from cassandra.cluster import Cluster
from cassandra.query import SimpleStatement
from fastapi import Depends, FastAPI, HTTPException
from hashids import Hashids
from pydantic import BaseModel

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# ==========================================
# 1. DOMAIN LAYER (Value Objects)
# ==========================================


class CouponCode:
    """
    Value Object: Garante consistência e imutabilidade.
    Reflete a regra de 'Texto Curto' e validação básica.
    """

    def __init__(self, value: str):
        self._ensure_is_valid(value)
        self._value = value

    def _ensure_is_valid(self, value: str):
        if not value:
            raise ValueError("Coupon code cannot be empty")
        # PDF ref: 7 caracteres cobrem 10 anos com folga [cite: 184]
        if len(value) > 7:
            raise ValueError("Coupon code exceeds maximum length (7 chars)")
        if not value.isalnum():
            raise ValueError("Coupon code must be alphanumeric")

    def __str__(self) -> str:
        return self._value


# ==========================================
# 2. SERVICE LAYER (Interfaces & Strategies)
# ==========================================


class SequenceGenerator(ABC):
    """Interface para geração de IDs únicos (Strategy Pattern)"""

    @abstractmethod
    def next_id(self) -> int:
        pass


class EncoderStrategy(ABC):
    """
    Interface para definir como transformamos um ID inteiro em String.
    Permite trocar entre 'Puro' (pybase62) e 'Ofuscado' (hashids).
    """

    @abstractmethod
    def encode(self, uid: int) -> str:
        pass

    @abstractmethod
    def decode(self, code: str) -> int:
        pass


# --- Implementação 1: Matemática Pura (Slide 10) ---
class StandardBase62Strategy(EncoderStrategy):
    """
    Usa a lib 'pybase62'.
    Vantagem: Padrão de mercado.
    Desvantagem: Gera IDs sequenciais previsíveis (1->1, 2->2, 100->1C).
    Alerta: 'IDs incrementais são previsibilidade'.
    """

    def encode(self, uid: int) -> str:
        # A lib pybase62 espera int e retorna str
        return base62.encode(uid)

    def decode(self, code: str) -> int:
        try:
            return base62.decode(code)
        except ValueError:
            raise ValueError("Invalid Base62 string")


# --- Implementação 2: Ofuscação Segura (Slide 13) ---
class HashIdsStrategy(EncoderStrategy):
    """
    Usa a lib 'hashids'.
    Implementa exatamente o conceito de 'Base62 Shuffle + Secret Key'[cite: 202].
    Gera strings pseudo-aleatórias a partir de IDs sequenciais.
    """

    def __init__(self, salt: str = "MagaluBlackFriday", min_length: int = 7):
        # A lib hashids já implementa o embaralhamento e a chave secreta (salt)
        self._hasher = Hashids(salt=salt, min_length=min_length)

    def encode(self, uid: int) -> str:
        return self._hasher.encode(uid)

    def decode(self, code: str) -> int:
        decoded_tuple = self._hasher.decode(code)
        self._check_decoding(decoded_tuple)
        return decoded_tuple[0]

    def _check_decoding(self, decoded: Tuple[int, ...]):
        # Object Calisthenics: Fail fast
        if not decoded:
            raise ValueError("Invalid Hashid code")


# ==========================================
# 3. APPLICATION LAYER (Facade)
# ==========================================


class CouponManager:
    """
    Orquestrador. Não sabe qual biblioteca está sendo usada (DIP).
    Garante o fluxo: ID Único -> Conversão -> Value Object.
    """

    def __init__(self, sequencer: SequenceGenerator, encoder: EncoderStrategy):
        self._sequencer = sequencer
        self._encoder = encoder

    def generate(self) -> CouponCode:
        # 1. Obter ID sequencial (1, 2, 3...)
        next_uid = self._sequencer.next_id()

        # 2. Converter usando a estratégia injetada (pybase62 ou hashids)
        encoded_string = self._encoder.encode(next_uid)

        return CouponCode(encoded_string)

    def validate(self, code_str: str) -> dict:
        """
        Valida matematicamente o cupom revertendo o processo.
        Zero consulta ao banco.
        """
        try:
            # Tenta instanciar o VO (valida formato básico)
            coupon = CouponCode(code_str)

            # Tenta decodificar (valida a lógica matemática/salt)
            original_id = self._encoder.decode(str(coupon))

            return {"valid": True, "original_id": original_id, "status": "Verified via Math/Salt"}
        except ValueError as e:
            return {"valid": False, "error": str(e)}


# ==========================================
# 4. INFRASTRUCTURE (Adapters)
# ==========================================


class RedisMockSequencer(SequenceGenerator):
    """Simula um contador atômico no Redis (INCR key)"""

    def __init__(self):
        # Começando de um número maior para exemplos mais bonitos
        self._current = 10500

    def next_id(self) -> int:
        self._current += 1
        return self._current


# --- Cassandra Repository ---
class CouponRepository(ABC):
    """Interface para persistência de cupons"""

    @abstractmethod
    def save(self, coupon_id: int, code: str) -> None:
        pass

    @abstractmethod
    def find_by_code(self, code: str) -> dict | None:
        pass

    @abstractmethod
    def mark_as_used(self, code: str) -> bool:
        pass


class CassandraConnection:
    """Gerencia conexão com Cassandra (Singleton)"""

    _instance = None
    _session = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def connect(self):
        if self._session is None:
            host = os.getenv("CASSANDRA_HOST", "localhost")
            port = int(os.getenv("CASSANDRA_PORT", "9042"))
            keyspace = os.getenv("CASSANDRA_KEYSPACE", "coupon_system")

            logger.info(f"Connecting to Cassandra at {host}:{port}")
            cluster = Cluster([host], port=port)
            self._session = cluster.connect()

            # Create keyspace if not exists
            self._session.execute(
                f"""
                CREATE KEYSPACE IF NOT EXISTS {keyspace}
                WITH replication = {{'class': 'SimpleStrategy', 'replication_factor': 1}}
            """
            )
            self._session.set_keyspace(keyspace)

            # Create table for coupons
            self._session.execute(
                """
                CREATE TABLE IF NOT EXISTS coupons (
                    code TEXT PRIMARY KEY,
                    coupon_id BIGINT,
                    created_at TIMESTAMP,
                    used_at TIMESTAMP,
                    is_used BOOLEAN
                )
            """
            )

            # Create table for sequence (counter)
            self._session.execute(
                """
                CREATE TABLE IF NOT EXISTS sequences (
                    name TEXT PRIMARY KEY,
                    current_value COUNTER
                )
            """
            )

            logger.info("Cassandra connection established and schema created")

        return self._session

    @property
    def session(self):
        if self._session is None:
            self.connect()
        return self._session


class CassandraCouponRepository(CouponRepository):
    """Implementação Cassandra do repositório de cupons"""

    def __init__(self, connection: CassandraConnection):
        self._connection = connection

    def save(self, coupon_id: int, code: str) -> None:
        session = self._connection.session
        session.execute(
            """
            INSERT INTO coupons (code, coupon_id, created_at, is_used)
            VALUES (%s, %s, %s, %s)
            """,
            (code, coupon_id, datetime.now(timezone.utc), False),
        )
        logger.info(f"Coupon saved: {code} (ID: {coupon_id})")

    def find_by_code(self, code: str) -> dict | None:
        session = self._connection.session
        result = session.execute(
            "SELECT code, coupon_id, created_at, used_at, is_used FROM coupons WHERE code = %s",
            (code,),
        )
        row = result.one()
        if row:
            return {
                "code": row.code,
                "coupon_id": row.coupon_id,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "used_at": row.used_at.isoformat() if row.used_at else None,
                "is_used": row.is_used,
            }
        return None

    def mark_as_used(self, code: str) -> bool:
        session = self._connection.session
        # Check if exists and not used
        existing = self.find_by_code(code)
        if not existing:
            return False
        if existing["is_used"]:
            return False

        session.execute(
            "UPDATE coupons SET is_used = %s, used_at = %s WHERE code = %s",
            (True, datetime.now(timezone.utc), code),
        )
        logger.info(f"Coupon marked as used: {code}")
        return True


class CassandraSequencer(SequenceGenerator):
    """Usa Cassandra Counter para gerar IDs únicos"""

    def __init__(self, connection: CassandraConnection, sequence_name: str = "coupon_seq"):
        self._connection = connection
        self._sequence_name = sequence_name

    def next_id(self) -> int:
        session = self._connection.session
        # Increment counter
        session.execute(
            "UPDATE sequences SET current_value = current_value + 1 WHERE name = %s",
            (self._sequence_name,),
        )
        # Read current value
        result = session.execute(
            "SELECT current_value FROM sequences WHERE name = %s",
            (self._sequence_name,),
        )
        row = result.one()
        return row.current_value if row else 1


# ==========================================
# 5. FASTAPI SETUP
# ==========================================

# Global connection (initialized on startup)
cassandra_conn: CassandraConnection | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Gerencia ciclo de vida da aplicação"""
    global cassandra_conn
    # Startup: connect to Cassandra
    cassandra_conn = CassandraConnection()
    try:
        cassandra_conn.connect()
        logger.info("Application started with Cassandra connection")
    except Exception as e:
        logger.warning(f"Cassandra not available, running in mock mode: {e}")
        cassandra_conn = None
    yield
    # Shutdown
    logger.info("Application shutting down")


app = FastAPI(
    title="Coupon System",
    description="Implementação do 'Engenharia por trás do Simples' com Cassandra",
    lifespan=lifespan,
)


# Dependency Injection
def get_cassandra_connection() -> CassandraConnection | None:
    return cassandra_conn


def get_coupon_repository(
    conn: CassandraConnection | None = Depends(get_cassandra_connection),
) -> CouponRepository | None:
    if conn:
        return CassandraCouponRepository(conn)
    return None


def get_sequencer(
    conn: CassandraConnection | None = Depends(get_cassandra_connection),
) -> SequenceGenerator:
    if conn:
        return CassandraSequencer(conn)
    return RedisMockSequencer()  # Fallback para mock


def get_secure_manager(sequencer: SequenceGenerator = Depends(get_sequencer)) -> CouponManager:
    """
    Fábrica que monta a versão SEGURA (Hashids).
    Recomendada pelo Slide 13 para evitar engenharia reversa.
    """
    salt = os.getenv("HASHIDS_SALT", "MySecretKey2025")
    encoder = HashIdsStrategy(salt=salt)
    return CouponManager(sequencer, encoder)


def get_simple_manager(sequencer: SequenceGenerator = Depends(get_sequencer)) -> CouponManager:
    """
    Fábrica que monta a versão SIMPLES (pybase62).
    Apenas para comparação didática (Slide 10).
    """
    encoder = StandardBase62Strategy()
    return CouponManager(sequencer, encoder)


class ResponseModel(BaseModel):
    coupon: str
    valid: bool = True
    metadata: dict


class CouponDetailModel(BaseModel):
    code: str
    coupon_id: int
    created_at: str | None
    used_at: str | None
    is_used: bool


@app.get("/health")
def health_check(conn: CassandraConnection | None = Depends(get_cassandra_connection)):
    """Health check endpoint"""
    return {
        "status": "healthy",
        "cassandra": "connected" if conn else "disconnected (mock mode)",
    }


@app.post("/generate/secure", response_model=ResponseModel)
def generate_secure(
    manager: CouponManager = Depends(get_secure_manager),
    repo: CouponRepository | None = Depends(get_coupon_repository),
):
    """Gera cupom ofuscado (Ex: 'Nx7z1a') usando Hashids e salva no Cassandra."""
    code = manager.generate()
    code_str = str(code)

    # Decode para obter o ID original e salvar
    encoder = HashIdsStrategy(salt=os.getenv("HASHIDS_SALT", "MySecretKey2025"))
    coupon_id = encoder.decode(code_str)

    if repo:
        repo.save(coupon_id, code_str)

    return {
        "coupon": code_str,
        "metadata": {
            "strategy": "Hashids (Obfuscated)",
            "persisted": repo is not None,
        },
    }


@app.post("/generate/simple", response_model=ResponseModel)
def generate_simple(
    manager: CouponManager = Depends(get_simple_manager),
    repo: CouponRepository | None = Depends(get_coupon_repository),
):
    """Gera cupom sequencial (Ex: '2Bh') usando pybase62 e salva no Cassandra."""
    code = manager.generate()
    code_str = str(code)

    # Decode para obter o ID original
    coupon_id = base62.decode(code_str)

    if repo:
        repo.save(coupon_id, code_str)

    return {
        "coupon": code_str,
        "metadata": {
            "strategy": "pybase62 (Pure Math)",
            "persisted": repo is not None,
        },
    }


@app.get("/validate/{code}")
def validate(
    code: str,
    manager: CouponManager = Depends(get_secure_manager),
    repo: CouponRepository | None = Depends(get_coupon_repository),
):
    """Valida o cupom revertendo o Hashid e verifica no banco."""
    result = manager.validate(code)

    if not result["valid"]:
        raise HTTPException(status_code=400, detail=result)

    # Se temos banco, enriquecer com dados persistidos
    if repo:
        db_data = repo.find_by_code(code)
        if db_data:
            result["persisted"] = True
            result["is_used"] = db_data["is_used"]
            result["created_at"] = db_data["created_at"]
        else:
            result["persisted"] = False

    return {"coupon": code, "metadata": result}


@app.get("/coupon/{code}", response_model=CouponDetailModel)
def get_coupon(code: str, repo: CouponRepository | None = Depends(get_coupon_repository)):
    """Busca detalhes do cupom no Cassandra."""
    if not repo:
        raise HTTPException(status_code=503, detail="Database not available")

    coupon = repo.find_by_code(code)
    if not coupon:
        raise HTTPException(status_code=404, detail="Coupon not found")

    return coupon


@app.post("/coupon/{code}/use")
def use_coupon(code: str, repo: CouponRepository | None = Depends(get_coupon_repository)):
    """Marca o cupom como usado."""
    if not repo:
        raise HTTPException(status_code=503, detail="Database not available")

    success = repo.mark_as_used(code)
    if not success:
        coupon = repo.find_by_code(code)
        if not coupon:
            raise HTTPException(status_code=404, detail="Coupon not found")
        if coupon["is_used"]:
            raise HTTPException(status_code=409, detail="Coupon already used")

    return {"code": code, "status": "used", "message": "Coupon successfully redeemed"}
