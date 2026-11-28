
from django.urls import path
from django.http import JsonResponse


def api_root(request):

    return JsonResponse({
        "message": "Welcome to Sub Book Storage API",
        "status": "success",
    })


urlpatterns = [

    path(
        "",
        api_root,
        name="api-root",
    ),

]
