# -*- coding: utf-8 -*-
"""
سياسة كلمات المرور المؤسسية لتطبيق راصد (RAASID Password Policy):
- الحد الأدنى لطول كلمة المرور: 8 أحرف أو خانات.
- قبول كلمات المرور المكونة من 8 خانات أو أكثر (أحرف فقط، أرقام فقط، أو مزيج).
- عدم اشتراط أحرف كبيرة أو صغيرة أو أرقام أو رموز خاصة.
- السماح بكلمات المرور النصية العادية واللغتين العربية والإنجليزية.
- السماح باحتواء كلمة المرور على اسم المستخدم أو جزء منه دون رفضها لهذا السبب.
- إرجاع رسائل إرشادية عربية واضحة ودقيقة.
"""

from typing import Tuple, Optional
import config


def validate_password_strength(
    password: str,
    username: str = '',
    full_name: str = '',
    min_length: Optional[int] = None
) -> Tuple[bool, str]:
    """
    التحقق من صحة كلمة المرور ومطابقتها للسياسة المؤسسية (حد أدنى 8 خانات).

    :param password: كلمة المرور المراد فحصها
    :param username: اسم المستخدم المرتبط (مسموح باحتواء كلمة المرور عليه)
    :param full_name: الاسم الكامل للمستخدم
    :param min_length: الطول الأدنى المخصص (افتراضياً 8 خانات من config)
    :return: (is_valid: bool, error_message: str)
    """
    if not password or not str(password).strip():
        return False, "كلمة المرور مطلوبة ولا يمكن أن تكون فارغة."

    required_length = min_length if min_length is not None else getattr(config, 'AUTH_PASSWORD_MIN_LENGTH', 8)
    if len(str(password)) < required_length:
        return False, f"يجب ألا يقل طول كلمة المرور عن {required_length} أحرف أو خانات."

    return True, ""
