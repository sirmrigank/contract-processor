from rest_framework.pagination import PageNumberPagination


class BoundedPageNumberPagination(PageNumberPagination):
    """Standard page-number pagination, but lets a caller ask for a larger
    page via ?page_size=, capped at MAX_PAGE_SIZE. The UI's batch-detail
    view uses this to fetch every document of a batch (at most 1,000) in
    one request rather than paging through 50 at a time.
    """

    page_size_query_param = "page_size"
    max_page_size = 1000
