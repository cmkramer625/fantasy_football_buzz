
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

## Source Classification and Player-Season Features

Notebooks 07–08 complete source attribution and preseason feature aggregation
for development seasons 2023–2024. Notebook 07 consumes the frozen Notebook 06
player-post sentiment output, checks exact keys against the frozen matcher,
and produces conservative Coach, Reporter, Fan, Other, Mixed, and Unknown
source labels. Notebook 08 left-joins these records to all 354 Yahoo-eligible
player-seasons and creates a 34-column feature table.

Run from the repository root with the `fantasy-football` kernel:

```bash
.venv/bin/jupyter nbconvert --to notebook --execute --inplace \
  --ExecutePreprocessor.kernel_name=fantasy-football \
  notebooks/07_Source_Classification.ipynb
.venv/bin/jupyter nbconvert --to notebook --execute --inplace \
  --ExecutePreprocessor.kernel_name=fantasy-football \
  notebooks/08_Player_Season_Feature_Engineering.ipynb
```

Private player-post and player-season outputs are written under ignored
`data/source_output/` and `data/feature_output/`. The public feature interface
and data dictionary are documented in
[Notebook 08 feature interface](./docs/Notebook_08_Player_Season_Feature_Interface.md)
and [the feature dictionary](./docs/Player_Season_Feature_Dictionary.json).
The development source distribution and limitations are documented in
[Notebook 07 source interface](./docs/Notebook_07_Source_Classification_Interface.md).
No 2025 holdout text or NFL outcomes are loaded by these notebooks.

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
- [x] Sentiment analysis completed
- [x] Source classification completed (development only)
- [x] Player-season feature engineering completed (development only)
- [x] Data integration and ADP/outcome reconciliation completed
- [x] Predictive modeling freeze and 2023–2024 validation completed
- [x] Controlled 2025 holdout evaluation completed
- [x] Continuous Ridge regression remediation and canonical rank outcomes completed
- [ ] Document vectorization completed
- [ ] Final report completed
- [ ] Presentation completed

## Frozen regression replay

After setting up the project environment, replay the corrected nested Ridge
comparison from existing integrated artifacts without rerunning raw Reddit
processing or retuning 2025:

```bash
.venv/bin/python -m scripts.reproduce_regression_results \
  --root . \
  --output data/regression_output/replayed_regression_comparison.csv
```

The replay validates the supplemental freeze, M0–M3 feature allowlists,
Ridge alpha grid, M2 primary selection, and comparison against the authoritative
artifact. Aggregate findings and report-ready figures can be regenerated with:

```bash
.venv/bin/python -m scripts.generate_regression_report
```
