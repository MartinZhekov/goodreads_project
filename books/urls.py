from django.urls import path

from . import views

urlpatterns = [
    # ── HTML UI ──────────────────────────────────────────────────────────────
    path("", views.home, name="home"),
    path("books/", views.book_list, name="book_list"),
    path("books/<int:pk>/", views.book_detail, name="book_detail"),
    path("books/<int:pk>/shelf/", views.shelf_update, name="shelf_update"),
    path("books/<int:pk>/shelf/remove/", views.shelf_remove, name="shelf_remove"),
    path("books/<int:pk>/review/", views.book_review, name="book_review"),
    path("my-books/", views.my_shelf, name="my_shelf"),
    path("books/isbn/<str:isbn>/", views.ol_isbn_preview, name="ol_isbn_preview"),
    path("api/books/search/isbn/<str:isbn>/", views.OpenLibraryIsbnSearchView.as_view(), name="search_books_by_isbn"),
    path("api/books/import/<str:isbn>/", views.OpenLibraryImportView.as_view(), name="book_import"),
    path("api/books/", views.BookListCreateView.as_view(), name="books_list"),
    path("api/books/<int:pk>/", views.BookDetailView.as_view(), name="books_detail"),
    path("api/books/<int:pk>/reviews/", views.BookReviewListView.as_view(), name="book_reviews"),
    path("api/my-books/<int:pk>/", views.UserBookListCreateView.as_view(), name="my_books"),
    path("api/my-books/<int:pk>/update/", views.UserBookUpdateView.as_view(), name="my_books_update"),
    path("api/search/<str:searched>/", views.OpenLibrarySearchView.as_view(), name="search_books"),
]