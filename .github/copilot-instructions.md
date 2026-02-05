# Copilot Instructions - Coupon System

## Visão Geral do Projeto

Sistema de geração de cupons escalável (100M+ cupons) para cenários de alta demanda como Black Friday. Baseado na palestra "Engenharia por trás do Simples" — converte IDs sequenciais em códigos curtos alfanuméricos usando codificação Base62.

## Arquitetura em Camadas

O projeto segue **Clean Architecture** com separação clara em `main.py`:

1. **Domain Layer** — Value Objects (`CouponCode`): validação e imutabilidade
2. **Service Layer** — Interfaces abstratas (`SequenceGenerator`, `EncoderStrategy`)
3. **Application Layer** — Orquestrador (`CouponManager`): coordena geração/validação
4. **Infrastructure Layer** — Adapters concretos (`RedisMockSequencer`)

## Padrões de Design Utilizados

- **Strategy Pattern**: `EncoderStrategy` permite trocar entre `StandardBase62Strategy` (previsível) e `HashIdsStrategy` (ofuscado)
- **Dependency Injection**: via `Depends()` do FastAPI — sempre use factories como `get_secure_manager()`
- **Value Object**: `CouponCode` valida no construtor (fail-fast), máximo 7 caracteres alfanuméricos

## Convenções Específicas

### Validação de Cupons

Cupons são validados **matematicamente** (decode do hash), sem consulta a banco de dados:

```python
original_id = self._encoder.decode(str(coupon))  # Reverte o processo
```

### Estratégias de Encoding

| Estratégia               | Lib        | Uso                                       |
| ------------------------ | ---------- | ----------------------------------------- |
| `StandardBase62Strategy` | `pybase62` | Didático — IDs sequenciais previsíveis    |
| `HashIdsStrategy`        | `hashids`  | **Produção** — ofuscação com salt secreto |

### Regras de Negócio

- Cupons têm **máximo 7 caracteres** (cobre 10 anos de geração)
- Sempre use `HashIdsStrategy` em produção para evitar engenharia reversa
- Salt do Hashids é a "chave secreta" — nunca exponha

## Comandos de Desenvolvimento

```bash
# Ambiente virtual
source .venv/bin/activate

# Executar servidor
uvicorn main:app --reload

# Testar endpoints
curl -X POST http://localhost:8000/generate/secure
curl http://localhost:8000/validate/{codigo}
```

## Extensibilidade

Para adicionar novas estratégias de encoding:

1. Crie classe implementando `EncoderStrategy` com métodos `encode()` e `decode()`
2. Crie factory function similar a `get_secure_manager()`
3. Adicione novo endpoint injetando via `Depends()`

Para persistência real: substitua `RedisMockSequencer` por implementação com Redis (`INCR` atômico).
