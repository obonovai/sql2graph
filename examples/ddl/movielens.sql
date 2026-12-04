-- Relational schema for the MovieLens dataset (ml-latest-small), normalized.
--
-- Differences from the raw CSV files:
--   * users is derived from the distinct user ids in ratings.csv and tags.csv;
--   * the pipe-separated movies.genres string is split into genres + movie_genres;
--   * release_year is split out of the raw title, e.g. "Toy Story (1995)";
--   * the raw epoch "timestamp" columns become rated_at and tagged_at;
--   * tags gets a surrogate tag_id, because one user can tag a movie many times.

CREATE TABLE users (
    user_id      INTEGER PRIMARY KEY
);

CREATE TABLE movies (
    movie_id     INTEGER PRIMARY KEY,
    title        VARCHAR(255),
    release_year INTEGER
);

CREATE TABLE genres (
    genre_id     INTEGER PRIMARY KEY,
    name         VARCHAR(32)
);

CREATE TABLE movie_genres (
    movie_id     INTEGER REFERENCES movies(movie_id),
    genre_id     INTEGER REFERENCES genres(genre_id),
    PRIMARY KEY (movie_id, genre_id)
);

CREATE TABLE ratings (
    user_id      INTEGER REFERENCES users(user_id),
    movie_id     INTEGER REFERENCES movies(movie_id),
    rating       DECIMAL(2, 1),
    rated_at     TIMESTAMP,
    PRIMARY KEY (user_id, movie_id)
);

CREATE TABLE tags (
    tag_id       INTEGER PRIMARY KEY,
    user_id      INTEGER REFERENCES users(user_id),
    movie_id     INTEGER REFERENCES movies(movie_id),
    tag          VARCHAR(255),
    tagged_at    TIMESTAMP
);

CREATE TABLE links (
    movie_id     INTEGER PRIMARY KEY REFERENCES movies(movie_id),
    imdb_id      VARCHAR(16),
    tmdb_id      INTEGER
);
