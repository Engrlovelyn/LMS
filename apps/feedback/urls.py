from django.urls import path

from . import views

app_name = "feedback"

urlpatterns = [
    path("submit/", views.feedback_submit, name="submit"),
    path("mine/", views.feedback_my_reports, name="my_reports"),
    path("admin/", views.feedback_inbox, name="admin_list"),
    path("admin/<int:pk>/", views.feedback_detail, name="detail"),
    path("admin/<int:pk>/status/", views.feedback_update_status, name="update_status"),
    path("admin/<int:pk>/image/", views.feedback_image, name="image"),
    path("admin/<int:pk>/download/", views.feedback_download, name="download"),
]
