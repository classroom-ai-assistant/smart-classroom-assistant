"""Application errors.

Every error the API returns has the same shape:
    {"error": {"code": "...", "message": "<Arabic, for the teacher>", "details": [...]}}
Messages never expose internals (rules section 11).
"""

from typing import Any


class AppError(Exception):
    status_code: int = 500
    code: str = "internal_error"
    message: str = "حدث خطأ غير متوقع، حاولي مرة أخرى"

    def __init__(self, message: str | None = None, *, details: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message or self.message)
        if message is not None:
            self.message = message
        self.details = details or []


class AuthenticationError(AppError):
    status_code = 401
    code = "unauthenticated"
    message = "الرجاء تسجيل الدخول مرة أخرى"


class NotFoundError(AppError):
    status_code = 404
    code = "not_found"
    message = "العنصر غير موجود"


class ValidationFailedError(AppError):
    status_code = 422
    code = "validation_failed"
    message = "تحقّقي من الحقول المحددة"


class ConflictError(AppError):
    status_code = 409
    code = "conflict"
    message = "العنصر موجود من قبل"


class ServiceUnavailableError(AppError):
    status_code = 503
    code = "service_unavailable"
    message = "الخدمة غير متاحة حالياً، حاولي بعد قليل"


class AiUnavailableError(AppError):
    status_code = 503
    code = "ai_unavailable"
    message = "خدمة الذكاء غير مفعّلة حالياً"


class AiFailedError(AppError):
    status_code = 502
    code = "ai_failed"
    message = "تعذّر تجهيز المحتوى بالذكاء الآن، حاولي مرة أخرى"


class AiRateLimitedError(AppError):
    status_code = 429
    code = "ai_rate_limited"
    message = "وصلتِ للحد المسموح من طلبات الذكاء، حاولي بعد قليل"


class AiRejectedError(AppError):
    status_code = 422
    code = "ai_rejected"
    message = "تعذّر تجهيز محتوى مناسب لهذا الطلب، جرّبي صياغة مختلفة"


class AiBusyError(AppError):
    status_code = 503
    code = "ai_busy"
    message = "خدمة الذكاء تواجه ضغطًا الآن، حاولي بعد دقيقة"


class AiBudgetExceededError(AppError):
    """The month's estimated OpenAI spend reached AI_BUDGET_USD (J-3)."""

    status_code = 429
    code = "ai_budget_exceeded"
    message = "انتهى رصيد الذكاء الاصطناعي لهذا الشهر. تعمل الحكايات ذات الصوت الجاهز بشكل طبيعي"


class TooManyAttemptsError(AppError):
    status_code = 429
    code = "too_many_attempts"
    message = "محاولات كثيرة، انتظري خمس دقائق ثم حاولي مرة أخرى"


class ReauthRequiredError(AppError):
    """Not 401: the session is valid, she only needs to type her password again."""

    status_code = 403
    code = "reauth_required"
    message = "اكتبي كلمة مرور حسابك للتأكيد"
