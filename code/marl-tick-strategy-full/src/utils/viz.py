import numpy as np, matplotlib.pyplot as plt

def plot_series(x, title="series", save=None):
    plt.figure(figsize=(6,3)); plt.plot(x); plt.title(title); plt.tight_layout()
    if save: plt.savefig(save); plt.close()
    else: plt.show()
