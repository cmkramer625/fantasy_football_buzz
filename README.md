
# Fantasy Football Buzz

## BAIS 6100 - Text Analytics

### Research Question

Does offseason fantasy football buzz predict player
performance relative to average draft position (ADP)?

Does the predictive value of buzz differ depending on
whether it originates from coaches, reporters, or fans?

## Data Sources

- Reddit: r/fantasyfootball and r/DynastyFF
- Arctic Shift API: Historical Reddit data
- Yahoo Fantasy API: Preseason ADP
- nflreadpy / nflverse: NFL player performance

## Proposed Analytical Techniques

- Exploratory data analysis (EDA)
- Text cleaning and preprocessing
- Tokenization and stopword removal
- Stemming
- Unigram, bigram, and trigram analysis
- Sentiment analysis (VADER, TextBlob, AFINN)
- Timestamp alignment
- Document-term matrices (DTM)
- TF-IDF vectorization
- Document similarity
- Sparse linear models
- Predictive model evaluation

## Development Environment

- GitHub Codespaces
- Python 3.13
- Jupyter Notebooks
- GitHub Copilot
- pandas
- NumPy
- NLTK
- scikit-learn
- Matplotlib

## Repository Structure

- notebooks/ - Project analysis notebooks
- references/ - Private course reference materials
- .github/ - Copilot project instructions
- requirements.txt - Project dependencies
- requirements-lock.txt - Exact dependency versions
- nfl_explore.py - NFL data exploration
- reddit_explore.py - Reddit data exploration
- yahoo_adp_explore.py - Yahoo ADP exploration

## Development Guidelines

- Preserve original raw data.
- Follow course coding conventions.
- Document preprocessing and analytical decisions.
- Avoid data leakage.
- Use reproducible analytical methods.
- Do not commit credentials or restricted course materials.
- Develop and test changes in separate Git branches.

## Project Status

- [x] Research topic approved
- [x] Development environment configured
- [x] Python dependencies installed
- [x] Jupyter environment validated
- [x] Copilot instructions configured
- [x] Course reference materials organized
- [ ] Existing data collection scripts reviewed
- [ ] Data collection completed
- [ ] Exploratory data analysis completed
- [ ] Text preprocessing completed
- [ ] Sentiment analysis completed
- [ ] Document vectorization completed
- [ ] Predictive modeling completed
- [ ] Final report completed
- [ ] Presentation completed
