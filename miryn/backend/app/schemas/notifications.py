from pydantic import BaseModel, Field


class NotificationPreferences(BaseModel):
    checkin_reminders: bool = True
    weekly_digest: bool = True
    browser_push: bool = False
    data_retention: str = "forever"


class PushTokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=4096)
    platform: str = Field(default="android", max_length=20)
