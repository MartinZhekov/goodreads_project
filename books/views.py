import json
import urllib
import urllib.request
from io import BytesIO
from urllib import request
from urllib.parse import quote_plus
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.core.files.base import ContentFile
from django.core.paginator import Paginator
from django.db.models import Q, Avg
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib import messages
from django.http import HttpResponse
from django.contrib.auth import get_user_model
from rest_framework import generics, status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import BookSerializer, UserBookSerializer, BookReviewSerializer
from .models import Book, UserBook, Author
from .permissions import IsAdminOrReadOnly

User = get_user_model()

SHELF_CHOICES = [
    ('to_read', 'Want to Read'),
    ('reading', 'Currently Reading'),
    ('read', 'Read'),
]

RATING_CHOICES = [(Decimal(f'{x * 0.25:.2f}'), str(x * 0.25)) for x in range(4, 21)]


def home(request):
    featured_books = Book.objects.select_related('author').order_by('-id')[:12]
    stats = {
        'books': Book.objects.count(),
        'members': User.objects.count(),
        'reviews': UserBook.objects.exclude(review='').count(),
    }
    return render(request, 'home.html', {'featured_books': featured_books, 'stats': stats})


def _is_isbn(s):
    cleaned = s.replace('-', '').replace(' ', '')
    return cleaned.isdigit() and len(cleaned) in (10, 13)


def book_list(request):
    search = request.GET.get('search', '').strip()

    if search and _is_isbn(search):
        isbn = search.replace('-', '').replace(' ', '')
        existing = Book.objects.filter(isbn=isbn).first()
        if existing:
            return redirect('book_detail', pk=existing.pk)
        return redirect('ol_isbn_preview', isbn=isbn)

    queryset = Book.objects.select_related('author').prefetch_related('genres').annotate(
        avg_rating=Avg('user_books__rating')
    )
    if search:
        queryset = queryset.filter(
            Q(title__icontains=search) |
            Q(author__name__icontains=search) |
            Q(genres__name__icontains=search)
        ).distinct()

    paginator = Paginator(queryset, 20)
    page_obj = paginator.get_page(request.GET.get('page'))
    return render(request, 'books/list.html', {'page_obj': page_obj, 'search': search})


def book_detail(request, pk):
    book = get_object_or_404(
        Book.objects.select_related('author').prefetch_related('genres'), pk=pk
    )
    reviews = UserBook.objects.filter(book=book).exclude(review='').select_related('user').order_by('-updated_at')
    agg = UserBook.objects.filter(book=book, rating__isnull=False).aggregate(
        avg=Avg('rating'), count=Avg('rating')
    )
    rating_agg = UserBook.objects.filter(book=book, rating__isnull=False)
    avg_rating = rating_agg.aggregate(avg=Avg('rating'))['avg']
    rating_count = rating_agg.count()

    user_book = None
    if request.user.is_authenticated:
        user_book = UserBook.objects.filter(user=request.user, book=book).first()

    return render(request, 'books/detail.html', {
        'book': book,
        'reviews': reviews,
        'avg_rating': avg_rating,
        'rating_count': rating_count,
        'user_book': user_book,
        'shelf_choices': SHELF_CHOICES,
        'rating_choices': RATING_CHOICES,
    })


def ol_isbn_preview(request, isbn):
    try:
        book_data = _ol_fetch(f'https://openlibrary.org/isbn/{isbn}.json')
    except Exception:
        messages.error(request, f'ISBN {isbn} не е намерен в Open Library.')
        return redirect('book_list')

    author_name = 'Unknown'
    authors = book_data.get('authors', [])
    if authors:
        try:
            ad = _ol_fetch(f'https://openlibrary.org{authors[0]["key"]}.json')
            author_name = ad.get('name', 'Unknown')
        except Exception:
            pass

    description = book_data.get('description', '')
    if isinstance(description, dict):
        description = description.get('value', '')

    if request.method == 'POST' and request.user.is_authenticated:
        shelf_status = request.POST.get('status')
        if shelf_status not in dict(SHELF_CHOICES):
            shelf_status = 'to_read'

        book, created = Book.objects.get_or_create(
            isbn=isbn,
            defaults={
                'title': book_data.get('title', ''),
                'author': Author.objects.get_or_create(name=author_name)[0],
                'description': description,
            }
        )

        if created or not book.cover_image:
            cover = _ol_cover(isbn)
            if cover:
                book.cover_image.save(cover.name, cover, save=True)

        user_book, ub_created = UserBook.objects.get_or_create(
            user=request.user,
            book=book,
            defaults={'status': shelf_status}
        )
        if not ub_created:
            user_book.status = shelf_status
            user_book.save(update_fields=['status', 'updated_at'])

        label = dict(SHELF_CHOICES)[shelf_status]
        messages.success(request, f'"{book.title}" е добавена в "{label}".')
        return redirect('book_detail', pk=book.pk)

    already_imported = Book.objects.filter(isbn=isbn).exists()
    existing_book = Book.objects.filter(isbn=isbn).first()
    cover_url = f'https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg'

    return render(request, 'books/ol_preview.html', {
        'isbn': isbn,
        'title': book_data.get('title', ''),
        'author': author_name,
        'description': description,
        'publish_date': book_data.get('publish_date', ''),
        'already_imported': already_imported,
        'existing_book': existing_book,
        'shelf_choices': SHELF_CHOICES,
        'cover_url': cover_url,
    })


@login_required
def shelf_update(request, pk):
    book = get_object_or_404(Book, pk=pk)
    new_status = request.POST.get('status')
    if new_status not in dict(SHELF_CHOICES):
        return redirect('book_detail', pk=pk)

    user_book, _ = UserBook.objects.get_or_create(
        user=request.user, book=book,
        defaults={'status': new_status}
    )
    if user_book.status != new_status:
        user_book.status = new_status
        user_book.save(update_fields=['status', 'updated_at'])

    if request.headers.get('HX-Request'):
        return render(request, 'books/_shelf_widget.html', {
            'book': book,
            'user_book': user_book,
            'shelf_choices': SHELF_CHOICES,
        })
    return redirect('book_detail', pk=pk)


@login_required
def shelf_remove(request, pk):
    book = get_object_or_404(Book, pk=pk)
    UserBook.objects.filter(user=request.user, book=book).delete()

    if request.headers.get('HX-Request'):
        return render(request, 'books/_shelf_widget.html', {
            'book': book,
            'user_book': None,
            'shelf_choices': SHELF_CHOICES,
        })
    return redirect('book_detail', pk=pk)


@login_required
def book_review(request, pk):
    book = get_object_or_404(Book, pk=pk)
    user_book = get_object_or_404(UserBook, user=request.user, book=book)

    rating_raw = request.POST.get('rating')
    review_text = request.POST.get('review', '').strip()

    if rating_raw:
        try:
            rating = Decimal(rating_raw)
            user_book.rating = rating
        except Exception:
            pass
    user_book.review = review_text
    user_book.save(update_fields=['rating', 'review', 'updated_at'])

    messages.success(request, 'Review saved.')
    return redirect('book_detail', pk=pk)


@login_required
def my_shelf(request):
    current_status = request.GET.get('status', 'to_read')
    if current_status not in dict(SHELF_CHOICES):
        current_status = 'to_read'

    user_books = UserBook.objects.filter(
        user=request.user, status=current_status
    ).select_related('book', 'book__author').order_by('-updated_at')

    counts = {
        s: UserBook.objects.filter(user=request.user, status=s).count()
        for s, _ in SHELF_CHOICES
    }

    return render(request, 'books/my_shelf.html', {
        'user_books': user_books,
        'shelf_choices': SHELF_CHOICES,
        'current_status': current_status,
        'counts': counts,
        'to_read_count': counts.get('to_read', 0),
        'reading_count': counts.get('reading', 0),
        'read_count': counts.get('read', 0),
    })

class BookListCreateView(generics.ListCreateAPIView):
    serializer_class = BookSerializer
    permission_classes = (IsAdminOrReadOnly,)
    def get_queryset(self):
        queryset = Book.objects.select_related("author").prefetch_related("genres")
        search = self.request.query_params.get('search')
        if search:
            queryset = queryset.filter(Q(title__icontains=search) | Q(author__name__icontains=search)
                                       | Q(genres__name__icontains=search))

        return queryset

class BookDetailView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = (IsAdminOrReadOnly,)
    queryset = Book.objects.select_related("author").prefetch_related("genres")
    serializer_class = BookSerializer

class UserBookListCreateView(generics.ListCreateAPIView):
    serializer_class = UserBookSerializer
    permission_classes = (IsAuthenticated,)
    def get_queryset(self):
        queryset = UserBook.objects.filter(user=self.request.user).select_related("book")
        status_filter = self.request.query_params.get('status')
        if status_filter:
            queryset = queryset.filter(status=status_filter)

        return queryset

    def perform_create(self, serializer):
        book = get_object_or_404(Book, pk=self.kwargs['pk'])
        serializer.save(user=self.request.user, book=book)


class UserBookUpdateView(generics.RetrieveUpdateDestroyAPIView):
    permission_classes = (IsAuthenticated,)
    serializer_class = UserBookSerializer
    def get_object(self):
        return get_object_or_404(UserBook, user=self.request.user, book_pk=self.kwargs['pk'])


class BookReviewListView(generics.ListAPIView):
    serializer_class = BookReviewSerializer

    def get_queryset(self):
        return UserBook.objects.filter(
            book__pk=self.kwargs['pk'],
            review__gt=''
        ).select_related('user')


def _ol_fetch(url):
    req = urllib.request.Request(url, headers={'User-Agent': 'Goodreads/1.0'})
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.loads(response.read().decode())


def _ol_cover(isbn):
    url = f'https://covers.openlibrary.org/b/isbn/{isbn}-L.jpg'
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Goodreads/1.0'})
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = resp.read()
        # OL връща 1x1 gif ако корицата не съществува (~35 bytes)
        if len(data) < 500:
            return None
        return ContentFile(data, name=f'{isbn}.jpg')
    except Exception:
        return None

class OpenLibraryIsbnSearchView(APIView):

    def get(self, request, isbn):
        try:
            book_data = _ol_fetch(f'https://openlibrary.org/isbn/{isbn}.json')
        except Exception:
            return Response({'detail': 'There is no such book'}, status=status.HTTP_404_NOT_FOUND)

        description = book_data.get('description', '')

        if isinstance(description, dict):
            description = description.get('value', '')

        return Response({
            'title': book_data.get('title', ''),
            'author': book_data.get('author', ''),
            'isbn': isbn,
            'description': description,
            'publish_date': book_data.get('publish_date', ''),
            'already_imported': Book.objects.filter(isbn=isbn).exists()
        })

def get_isbn(searched):
    isbn = searched.replace(' ', '').replace('-', '')
    if isbn.isdigit() and len(isbn) in (10, 13):
        return isbn

    return None

def get_url(searched):

    if isbn:=get_isbn(searched):
        return f'https://openlibrary.org/isbn/{isbn}.json'

    genres = [
        'fantasy',
        'romance',
        'horror',
        'mystery',
        'science fiction',
        'thriller',
        'historical fiction'
    ]

    searched_genres = [genre.strip().lower() for genre in searched.split(',')]
    genres_field = ''
    if all(genre in genres for genre in searched_genres):
        genres_field = ' AND '.join(f'subject:{genre}' for genre in searched_genres)

    if genres_field:
        return f'https://openlibrary.org/search.json?q={quote_plus(genres_field)}'

    return f'https://openlibrary.org/search.json?q={searched.replace(' ', '+')}'


class OpenLibrarySearchView(APIView):

    def get(self, request, searched):

        if not searched:
            return Response({'detail': 'No search term'}, status=status.HTTP_400_BAD_REQUEST)

        # try:
        #     data = _ol_fetch(f'https://openlibrary.org/search.json?q={searched.replace(' ', '+')})')
        # except Exception:
        #     return Response({'detail': 'Not found'}, status=status.HTTP_404_NOT_FOUND)

        try:
            data = _ol_fetch(get_url(searched))
        except Exception:
            return Response({'detail': 'Not found'}, status=status.HTTP_404_NOT_FOUND)

        result = []

        if isbn:=get_isbn(searched):

            description = data.get('description', '')

            if isinstance(description, dict):
                description = description.get('value', '')

            return Response({
                'title': data.get('title', ''),
                'author': data.get('author', ''),
                'isbn': isbn,
                'description': description,
                'publish_date': data.get('publish_date', ''),
                'already_imported': Book.objects.filter(isbn=isbn).exists()
            })

        for book in data.get('docs', []):
            isbn = book.get('isbn', '')

            result.append({
                'title': book.get('title', ''),
                'author': book.get('author_name', ''),
                'isbn': isbn,
                'cover': book.get('cover_i', ''),
                'description': book.get('description', ''),
                'publish_date': book.get('first_publish_year', ''),
                'already_imported': Book.objects.filter(isbn=isbn).exists() if isbn else False
            })

        return Response({
            'total': data.get('numFound', 0),
            'results': result
        })


class OpenLibraryImportView(APIView):
    permission_classes = (IsAdminOrReadOnly,)

    def post(self, request, isbn):
        if Book.objects.filter(isbn=isbn).exists():
            return Response({'detail': 'Книга с този ISBN вече съществува.'}, status=status.HTTP_409_CONFLICT)

        try:
            book_data = _ol_fetch(f'https://openlibrary.org/isbn/{isbn}.json')
        except Exception:
            return Response({'detail': 'ISBN не е намерен в Open Library.'}, status=status.HTTP_404_NOT_FOUND)

        authors = book_data.get('authors', [])
        author_name = 'Unknown'
        if authors:
            try:
                author_data = _ol_fetch(f'https://openlibrary.org{authors[0]["key"]}.json')
                author_name = author_data.get('name', 'Unknown')
            except Exception:
                pass

        author, _ = Author.objects.get_or_create(name=author_name)

        description = book_data.get('description', '')
        if isinstance(description, dict):
            description = description.get('value', '')

        book = Book.objects.create(
            title=book_data.get('title', ''),
            author=author,
            isbn=isbn,
            description=description,
        )

        serializer = BookSerializer(book)
        return Response(serializer.data, status=status.HTTP_201_CREATED)


# class ActivityFeedView(generics.ListAPIView):
#     serializer_class = ActivitySerializer
#     permission_classes = (IsAuthenticated,)
#
#     def get_queryset(self):
#         followed_users = Follow.objects.filter(following=self.request.user).select_related("followed")
#         return Activity.objects.filter(user_book_user__in=followed_users).select_related("user_book")